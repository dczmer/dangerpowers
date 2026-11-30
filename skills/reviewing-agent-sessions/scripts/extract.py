#!/usr/bin/env python3
"""Streaming extractor for coding-agent session transcripts.

Reads a pi session JSONL without loading it whole, walks the active
branch of the session tree, honors compaction boundaries, masks secrets,
and emits a compact JSON extract: metadata, per-tool sizes (never tool
result content), and a conversation arc (user messages in full,
assistant text truncated). The raw JSONL stays on disk for drill-down
by entry id (`--drill`).

Adapter-based: `--adapter pi` is the only adapter in v1; new harnesses
plug in one normalizer function.
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone

# --- secrets masking ------------------------------------------------------
# Conservative: over-mask, never under-mask. Order matters; the first
# matching pattern wins for a span.
SECRET_PATTERNS = [
    (
        "private-key",
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?"
            r"-----END [A-Z ]*PRIVATE KEY-----",
            re.DOTALL,
        ),
    ),
    ("bearer", re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{8,}")),
    ("aws-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "api-key",
        re.compile(
            r"\b(?:sk|ghp|gho|ghu|ghs|ghr)[-_][A-Za-z0-9]{8,}\b"
            r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
            r"|\bxox[baprs]-[A-Za-z0-9-]{8,}\b"
        ),
    ),
    (
        "basic-auth",
        re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^@\s]+@", re.IGNORECASE),
    ),
    (
        "env-secret",
        re.compile(
            r"\b[A-Z0-9_]*(?:TOKEN|KEY|SECRET|PASSWORD|PASSWD)"
            r"[A-Z0-9_]*=[^\s'\"]+"
        ),
    ),
]


def mask(text):
    """Replace secret spans with [MASKED:<kind>]."""
    if not text:
        return text
    for kind, pat in SECRET_PATTERNS:
        text = pat.sub("[MASKED:%s]" % kind, text)
    return text


# --- helpers ---------------------------------------------------------------


def parse_ts(value):
    """Parse an ISO-8601 timestamp to epoch seconds; None on failure."""
    if not value:
        return None
    try:
        return (
            datetime.fromisoformat(value.replace("Z", "+00:00"))
            .astimezone(timezone.utc)
            .timestamp()
        )
    except ValueError:
        return None


def text_parts(content):
    """Join the text parts of a message content array."""
    if isinstance(content, str):
        return content
    parts = [
        c.get("text", "")
        for c in content or []
        if isinstance(c, dict) and c.get("type") == "text"
    ]
    return "\n".join(p for p in parts if p)


def args_excerpt(args):
    """JSON string of tool-call arguments with long string values
    truncated — the JSON stays parseable for detect.py."""
    if not isinstance(args, dict):
        return "{}"
    out = {}
    for key, value in args.items():
        if isinstance(value, str) and len(value) > 100:
            out[key] = value[:100]
        else:
            out[key] = value
    return mask(json.dumps(out, ensure_ascii=False))


def result_bytes(content):
    """Byte size of a tool result's text content (content never kept)."""
    if isinstance(content, str):
        return len(content.encode("utf-8", "replace"))
    total = 0
    for c in content or []:
        if isinstance(c, dict) and c.get("type") == "text":
            total += len(c.get("text", "").encode("utf-8", "replace"))
    return total


def slugify_cwd(cwd):
    """pi session-dir slug for a cwd: leading separator stripped,
    '/', '\\\\', ':' -> '-'."""
    return re.sub(r"[/\\:]", "-", (cwd or "").lstrip("/\\"))


def project_name(cwd):
    """Store project dir name: basename of the project root cwd."""
    return os.path.basename(cwd.rstrip("/")) or "unknown"


# --- pi adapter --------------------------------------------------------------
# A normalizer maps one parsed JSONL record to a small dict:
#   {"kind": ..., "id": ..., "parent": ...} plus kind-specific fields.
# Kinds: session, model_change, user, assistant, tool_result, system,
# compaction, branch_summary, context_edit, other.


def pi_normalize(rec):
    """Normalize one pi JSONL record (versions 1-3)."""
    t = rec.get("type")
    out = {
        "id": rec.get("id"),
        "parent": rec.get("parentId"),
        "timestamp": rec.get("timestamp"),
    }
    if t == "session":
        out.update(
            kind="session",
            session_id=rec.get("id"),
            cwd=rec.get("cwd"),
            version=rec.get("version", 1),
        )
    elif t == "model_change":
        out.update(
            kind="model_change",
            model="%s/%s"
            % (rec.get("provider", "?"), rec.get("modelId", "?")),
        )
    elif t == "message":
        msg = rec.get("message", {})
        role = msg.get("role", "other")
        kind = {"toolResult": "tool_result"}.get(role, role)
        out.update(kind=kind, role=role, message=msg)
    elif t == "compaction":
        out.update(
            kind="compaction",
            summary=rec.get("summary", ""),
            first_kept=rec.get("firstKeptEntryId"),
            tokens_before=rec.get("tokensBefore"),
        )
    elif t == "branch_summary":
        out.update(kind="branch_summary", summary=rec.get("summary", ""))
    elif t == "context_edit":
        out.update(
            kind="context_edit",
            target=rec.get("targetId"),
            replacement=rec.get("replacement"),
        )
    else:
        out.update(kind="other")
    return out


ADAPTERS = {"pi": pi_normalize}


# --- extraction --------------------------------------------------------------


class Extractor:
    """Two-pass streaming extraction. Pass 1 indexes ids/parents and
    metadata records; pass 2 processes only active-path entries."""

    def __init__(self, path, adapter, max_chars):
        self.path = path
        self.norm = ADAPTERS[adapter]
        self.max_chars = max_chars
        self.adapter = adapter

    def pass1(self):
        entries = {}  # id -> {"parent", "kind", "line"}
        order = []  # ids in file order
        msg_ids = 0  # message-like records carrying tree ids
        self.entries = entries
        self.order = order
        self.header = None
        self.model_changes = []
        self.compactions = []
        self.branch_summaries = []
        self.context_edits = []
        with open(self.path, encoding="utf-8", errors="replace") as fh:
            for lineno, raw in enumerate(fh):
                line = raw.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                n = self.norm(rec)
                kind = n["kind"]
                if kind == "session":
                    self.header = n
                elif kind == "model_change":
                    self.model_changes.append(n)
                elif kind == "compaction":
                    self.compactions.append(n)
                elif kind == "branch_summary":
                    self.branch_summaries.append(n)
                elif kind == "context_edit":
                    self.context_edits.append(n)
                if n["id"]:
                    entries[n["id"]] = {
                        "parent": n["parent"],
                        "kind": kind,
                        "line": lineno,
                    }
                    order.append(n["id"])
                    if kind in (
                        "user",
                        "assistant",
                        "tool_result",
                        "compaction",
                        "branch_summary",
                        "context_edit",
                    ):
                        msg_ids += 1
        # Active path: walk current leaf -> root via parentId.
        if msg_ids:
            leaf = order[-1]
            rev = []
            cur = leaf
            seen = set()
            while cur and cur in entries and cur not in seen:
                seen.add(cur)
                rev.append(cur)
                cur = entries[cur]["parent"]
            self.path_ids = list(reversed(rev))
        else:
            # Legacy v1: linear file, no ids/parents. Every record is
            # on the (only) path.
            self.path_ids = []
            self.legacy = True
            return
        self.legacy = False
        self.path_set = set(self.path_ids)

    def compaction_boundary(self):
        """Latest compaction on the active path wins. Returns (id of
        the entry the retained range starts at, count of path entries
        before it, id of that compaction record)."""
        if self.legacy or not hasattr(self, "path_set"):
            return None, 0, None
        on_path = [c for c in self.compactions if c["id"] in self.path_set]
        if not on_path:
            return None, 0, None
        latest = on_path[-1]
        first_kept = latest["first_kept"]
        if first_kept in self.path_set:
            before = self.path_ids.index(first_kept)
        else:
            before = 0
        return first_kept, before, latest["id"]

    def extract(self):
        self.pass1()
        boundary, compacted, boundary_compaction = self.compaction_boundary()
        past_boundary = self.legacy or boundary is None
        boundary_summary = None
        if boundary_compaction:
            for c in self.compactions:
                if c["id"] == boundary_compaction:
                    boundary_summary = mask(c["summary"])[:1000]
        removed = {
            ce["target"]
            for ce in self.context_edits
            if ce.get("replacement") is None
            and (self.legacy or ce["id"] in self.path_set)
        }
        context_edits_on_path = sum(
            1
            for ce in self.context_edits
            if self.legacy or ce["id"] in self.path_set
        )

        meta = {
            "id": (self.header or {}).get("session_id"),
            "cwd": (self.header or {}).get("cwd"),
            "version": (self.header or {}).get("version", 1),
            "models": [],
            "model_changes": [],
            "tokens": {
                "input": 0,
                "output": 0,
                "cacheRead": 0,
                "cacheWrite": 0,
                "total": 0,
            },
            "cost_total": 0.0,
            "compaction_count": 0,
            "compactions": [],
            "branch_summary_count": 0,
            "branch_summaries": [],
            "context_edit_count": context_edits_on_path,
            "off_path_entries": (
                0 if self.legacy else len(self.entries) - len(self.path_set)
            ),
            "compacted_entries": compacted,
            "tool_counts": {},
            "tool_result_bytes": {},
            "files_touched": [],
            "git_ops_count": 0,
            "subagent_dispatches": [],
            "skill_invocations": [],
            "coverage_limits": [],
        }
        arc = []
        calls = {}  # call_id -> info for pairing with results
        files = set()
        skills = set()
        models = []
        truncated = 0
        subagents = {}  # call_id -> dispatch record
        first_ts = last_ts = None
        tool_counts = {}
        tool_bytes = {}

        with open(self.path, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                n = self.norm(rec)
                kind = n["kind"]
                ts = parse_ts(n["timestamp"])
                if ts is not None:
                    first_ts = ts if first_ts is None else first_ts
                    last_ts = ts
                if kind in ("session", "model_change", "other"):
                    continue
                if kind == "compaction":
                    if self.legacy or n["id"] in self.path_set:
                        meta["compaction_count"] += 1
                        meta["compactions"].append(
                            {"id": n["id"], "tokensBefore": n["tokens_before"]}
                        )
                        # Fallback: boundary entry missing from the
                        # path — start at the compaction record.
                        if (
                            n["id"] == boundary_compaction
                            and boundary not in self.path_set
                        ):
                            past_boundary = True
                            arc.append(
                                {
                                    "id": n["id"],
                                    "kind": "compaction_summary",
                                    "text": boundary_summary,
                                }
                            )
                    continue
                if kind == "branch_summary":
                    if self.legacy or n["id"] in self.path_set:
                        meta["branch_summary_count"] += 1
                        meta["branch_summaries"].append(
                            mask(n["summary"])[:200]
                        )
                    continue
                if kind == "context_edit":
                    continue
                # message records
                msg = n["message"]
                if not self.legacy and n["id"] not in self.path_set:
                    continue
                on_path_id = n["id"]
                # The retained range starts at firstKeptEntryId, which
                # precedes the compaction record in file order. The
                # summary comes first in context, so it precedes the
                # retained entries in the arc.
                if not past_boundary and on_path_id == boundary:
                    past_boundary = True
                    arc.append(
                        {
                            "id": boundary_compaction,
                            "kind": "compaction_summary",
                            "text": boundary_summary,
                        }
                    )
                if kind == "user":
                    text = mask(text_parts(msg.get("content")))
                    if past_boundary and on_path_id not in removed:
                        arc.append(
                            {"id": on_path_id, "kind": "user", "text": text}
                        )
                elif kind == "assistant":
                    content = msg.get("content") or []
                    usage = msg.get("usage") or {}
                    for key in ("input", "output", "cacheRead", "cacheWrite"):
                        meta["tokens"][key] += int(usage.get(key) or 0)
                    meta["tokens"]["total"] += int(
                        usage.get("totalTokens") or 0
                    )
                    cost = usage.get("cost")
                    if isinstance(cost, dict):
                        meta["cost_total"] += float(cost.get("total") or 0.0)
                    elif cost is not None:
                        meta["cost_total"] += float(cost)
                    if msg.get("model"):
                        models.append(msg["model"])
                    tool_calls = []
                    text = mask(text_parts(content))
                    for c in content:
                        if not isinstance(c, dict):
                            continue
                        if c.get("type") != "toolCall":
                            continue
                        args = c.get("arguments") or {}
                        args_s = args_excerpt(args)
                        call = {
                            "id": c.get("id"),
                            "name": c.get("name"),
                            "args": args_s[:600],
                        }
                        tool_calls.append(call)
                        calls[c.get("id")] = {
                            "name": c.get("name"),
                            "args": args,
                            "ts": ts,
                            "entry": on_path_id,
                        }
                        name = c.get("name") or "?"
                        tool_counts[name] = tool_counts.get(name, 0) + 1
                        self._classify_call(
                            name,
                            args,
                            call["id"],
                            ts,
                            files,
                            skills,
                            meta,
                            subagents,
                        )
                    if text and len(text) > self.max_chars:
                        truncated += 1
                        text = text[: self.max_chars]
                    if past_boundary and on_path_id not in removed:
                        entry = {"id": on_path_id, "kind": "assistant"}
                        if text:
                            entry["text"] = text
                        if tool_calls:
                            entry["tool_calls"] = tool_calls
                        arc.append(entry)
                        for call in tool_calls:
                            calls[call["id"]]["arc_tc"] = call
                elif kind == "tool_result":
                    size = result_bytes(msg.get("content"))
                    name = msg.get("toolName") or "?"
                    tool_bytes.setdefault(
                        name, {"count": 0, "total": 0, "max": 0}
                    )
                    tb = tool_bytes[name]
                    tb["count"] += 1
                    tb["total"] += size
                    tb["max"] = max(tb["max"], size)
                    call = calls.get(msg.get("toolCallId"))
                    # Pair the result with its call's arc entry instead
                    # of emitting a separate arc entry — the arc scales
                    # with conversation turns, not entry count.
                    arc_tc = call.get("arc_tc") if call else None
                    if arc_tc is not None and on_path_id not in removed:
                        arc_tc["result_bytes"] = size
                        arc_tc["result_error"] = bool(msg.get("isError"))
                        arc_tc["result_id"] = on_path_id
                    if call and call["name"] == "subagent":
                        disp = subagents.get(msg.get("toolCallId"))
                        if disp is not None:
                            disp["result_bytes"] = size
                            if ts is not None and call["ts"] is not None:
                                disp["duration_s"] = round(ts - call["ts"], 1)

        meta["models"] = sorted(
            set(models) | {mc["model"] for mc in self.model_changes}
        )
        meta["model_changes"] = [
            {"model": mc["model"], "timestamp": mc["timestamp"]}
            for mc in self.model_changes
        ]
        meta["tool_counts"] = tool_counts
        meta["tool_result_bytes"] = tool_bytes
        meta["files_touched"] = sorted(files)
        meta["skill_invocations"] = sorted(skills)
        meta["subagent_dispatches"] = list(subagents.values())
        if first_ts is not None and last_ts is not None:
            meta["duration_s"] = round(last_ts - first_ts, 1)
            meta["started"] = datetime.fromtimestamp(
                first_ts, timezone.utc
            ).isoformat()
        limits = meta["coverage_limits"]
        if subagents:
            limits.append(
                "subagent cost attribution is unavailable "
                "in pi transcripts; dispatches listed "
                "without cost"
            )
        if truncated:
            limits.append(
                "%d assistant turns truncated to %d chars; "
                "drill into raw JSONL for full text"
                % (truncated, self.max_chars)
            )
        if meta["off_path_entries"]:
            limits.append(
                "%d off-path branch entries not extracted "
                "(drill-down only)" % meta["off_path_entries"]
            )
        if compacted:
            limits.append(
                "%d entries compacted away; only the "
                "compaction summary is visible" % compacted
            )
        return {
            "session_file": self.path,
            "adapter": self.adapter,
            "format_version": meta["version"],
            "metadata": meta,
            "arc": arc,
        }

    def _classify_call(
        self, name, args, call_id, ts, files, skills, meta, subagents
    ):
        path = args.get("path") if isinstance(args, dict) else None
        if name in ("read", "edit", "write") and isinstance(path, str):
            files.add(path)
            if path.endswith("SKILL.md") or "/skills/" in path:
                skills.add(path)
        command = args.get("command") if isinstance(args, dict) else ""
        if name == "bash" and isinstance(command, str):
            if re.search(r"\bgit\s", command):
                meta["git_ops_count"] += 1
        if name == "subagent":
            task = args.get("task", "") if isinstance(args, dict) else ""
            subagents[call_id] = {
                "call_id": call_id,
                "name": (
                    args.get("agent", "worker")
                    if isinstance(args, dict)
                    else "worker"
                ),
                "task_excerpt": mask(str(task))[:200],
                "result_bytes": None,
                "duration_s": None,
            }


# --- session selection -------------------------------------------------------


def head_info(path, max_lines=200):
    """Session header + first user message snippet, read cheaply."""
    norm = ADAPTERS["pi"]
    header, first_user = None, None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh):
            if i >= max_lines or (header and first_user):
                break
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            n = norm(rec)
            if n["kind"] == "session" and header is None:
                header = n
            elif n["kind"] == "user" and first_user is None:
                first_user = mask(text_parts(n["message"].get("content")))[:80]
    return header, first_user


def select_session(cwd):
    """Resolve the current session file. Prints the path on success,
    a JSON candidate list (exit 2) when ambiguous, an error (exit 3)
    when nothing matches."""
    env_file = os.environ.get("PI_SESSION_FILE")
    if env_file and os.path.isfile(env_file):
        print(env_file)
        return 0
    sessions_dir = os.path.expanduser("~/.pi/agent/sessions")
    slug = "--%s--" % slugify_cwd(cwd)
    candidates = []
    dirs = [os.path.join(sessions_dir, slug), sessions_dir]
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            if name.endswith(".jsonl"):
                candidates.append(os.path.join(d, name))
    matches = []
    for cand in candidates:
        try:
            header, snippet = head_info(cand)
        except OSError:
            continue
        if header and header.get("cwd") == cwd:
            matches.append(
                {
                    "file": cand,
                    "timestamp": header.get("timestamp"),
                    "first_user_message": snippet,
                }
            )
    if len(matches) == 1:
        print(matches[0]["file"])
        return 0
    if not matches:
        print(
            "no session file with cwd == %s under %s" % (cwd, sessions_dir),
            file=sys.stderr,
        )
        return 3
    matches.sort(key=lambda m: m.get("timestamp") or "", reverse=True)
    print(json.dumps(matches[:5], indent=2))
    print(
        "multiple sessions match this cwd; pick one and pass "
        "`sweep <path>`",
        file=sys.stderr,
    )
    return 2


# --- batch index -------------------------------------------------------------


def store_dir(harness, project):
    root = os.environ.get(
        "AGENT_REFLECTION_HOME",
        os.path.expanduser("~/.local/share/agent-reflection"),
    )
    return os.path.join(root, harness, project)


def build_index(paths, out_dir):
    """Incremental Tier-0 index: skip files whose (path, size, mtime)
    triple is already indexed. Rewrites index.ndjson."""
    index_path = os.path.join(out_dir, "index.ndjson")
    existing = {}
    if os.path.isfile(index_path):
        with open(index_path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                existing[rec["path"]] = rec
    kept, indexed = 0, 0
    out = []
    for path in paths:
        try:
            st = os.stat(path)
        except OSError:
            continue
        old = existing.get(path)
        if (
            old
            and old.get("size") == st.st_size
            and old.get("mtime") == st.st_mtime
        ):
            out.append(old)
            kept += 1
            continue
        summary = summarize(path)
        summary.update(path=path, size=st.st_size, mtime=st.st_mtime)
        out.append(summary)
        indexed += 1
    os.makedirs(out_dir, exist_ok=True)
    with open(index_path, "w", encoding="utf-8") as fh:
        for rec in out:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(
        json.dumps(
            {
                "index": index_path,
                "indexed": indexed,
                "skipped_unchanged": kept,
                "total": len(out),
            }
        )
    )
    return 0


def summarize(path):
    """Compact per-session record for the batch index (~2-5KB): full
    metadata plus the arc without assistant text."""
    ex = Extractor(path, "pi", max_chars=500).extract()
    compact_arc = []
    for e in ex["arc"]:
        if e["kind"] == "assistant":
            compact_arc.append(
                {
                    "id": e["id"],
                    "kind": "assistant",
                    "tool_calls": e.get("tool_calls", []),
                }
            )
        elif e["kind"] == "compaction_summary":
            compact_arc.append({"id": e["id"], "kind": "compaction_summary"})
        else:
            compact_arc.append(e)
    meta = ex["metadata"]
    return {
        "session_id": meta["id"],
        "cwd": meta["cwd"],
        "started": meta.get("started"),
        "duration_s": meta.get("duration_s"),
        "cost_total": meta["cost_total"],
        "tokens_total": meta["tokens"]["total"],
        "tool_counts": meta["tool_counts"],
        "coverage_limits": meta["coverage_limits"],
        "metadata": meta,
        "arc": compact_arc,
        "session_file": path,
    }


def drill(path, entry_id):
    """Print the raw (secret-masked) JSONL record for an entry id."""
    needle = '"id":"%s"' % entry_id
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if needle in line.replace(" ", ""):
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                print(mask(json.dumps(rec, indent=2, ensure_ascii=False)))
                return 0
    print("entry %s not found in %s" % (entry_id, path), file=sys.stderr)
    return 1


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("paths", nargs="*", help="transcript file(s)")
    ap.add_argument(
        "--adapter", default="pi", help="transcript adapter (only 'pi' in v1)"
    )
    ap.add_argument(
        "--max-chars",
        type=int,
        default=500,
        help="assistant text truncation per turn",
    )
    ap.add_argument(
        "--summary",
        action="store_true",
        help="emit the compact batch-index record",
    )
    ap.add_argument(
        "--select",
        action="store_true",
        help="resolve the current session file and exit",
    )
    ap.add_argument(
        "--cwd", default=os.getcwd(), help="cwd used by --select and --index"
    )
    ap.add_argument(
        "--index",
        action="store_true",
        help="build/update the batch index over paths",
    )
    ap.add_argument(
        "--drill",
        metavar="ENTRY_ID",
        help="print one raw record from the transcript",
    )
    ap.add_argument("--store-dir", help="override the batch index directory")
    args = ap.parse_args()

    if args.adapter not in ADAPTERS:
        ap.error("unknown adapter %r (v1 ships only 'pi')" % args.adapter)
    if args.select:
        return select_session(args.cwd)
    if args.index:
        out_dir = args.store_dir or store_dir("pi", project_name(args.cwd))
        return build_index(args.paths, out_dir)
    if not args.paths:
        ap.error("pass a transcript path")
    path = args.paths[0]
    if args.drill:
        return drill(path, args.drill)
    if args.summary:
        print(json.dumps(summarize(path), ensure_ascii=False))
    else:
        ex = Extractor(path, args.adapter, args.max_chars).extract()
        print(json.dumps(ex, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
