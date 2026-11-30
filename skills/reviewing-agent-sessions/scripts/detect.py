#!/usr/bin/env python3
"""Mechanical signal pre-pass over a session extract.

Deterministic detection only — never classifies, never proposes fixes.
Input: an extract produced by extract.py (or, with --index, the batch
index.ndjson of compact summaries). Output: a JSON list of findings,
each {signal, fingerprint, evidence, detail}. Fingerprints dedupe
across runs: <signal>:<normalized shape>.
"""

import argparse
import json
import os
import re
import sys

# Thresholds. Every number is a deliberate, documented choice:
ERROR_MIN_COUNT = 3  # below 3 errors, a rate is noise
ERROR_MIN_RATIO = 0.20  # 1 in 5 tool calls failing is friction
RETRY_MIN = 3  # 3 same-shape calls in a window = a loop
RETRY_WINDOW = 6  # consecutive tool calls examined
OVERSIZED_BYTES = 20480  # 20KB: beyond reading-in-context size
RE_READ_MIN = 3  # reading the same file a 3rd time = lost track
REPEAT_CMD_MIN = 4  # 4 identical command shapes = automation gap
SEQ_MIN = 3  # 3 consecutive dependent-free calls

# Signals skipped in spotlight mode (cluster/recurrence signals).
SPOTLIGHT_SKIP = {"retry-cluster", "repeat-command", "sequential-calls"}

CORRECTION_PATTERNS = [
    re.compile(r"^\s*no[,.]", re.IGNORECASE),
    re.compile(r"\bnot what i asked\b", re.IGNORECASE),
    re.compile(r"\bi already (said|told you|mentioned)\b", re.IGNORECASE),
    re.compile(
        r"\b(?:use|prefer)\s+[\w./-]+[, ]+(?:not|rather than)" r"\s+[\w./-]+",
        re.IGNORECASE,
    ),
    re.compile(r"\bstop\s+\w+ing\b", re.IGNORECASE),
    re.compile(r"\byou keep\b", re.IGNORECASE),
    re.compile(r"\bthat's wrong\b|\bwrong[,.]", re.IGNORECASE),
]

CLAIM_PATTERNS = [
    ("tests-pass", re.compile(r"\b(?:all )?tests pass\b", re.IGNORECASE)),
    ("checks-pass", re.compile(r"\bchecks pass\b", re.IGNORECASE)),
    ("verified", re.compile(r"\bverified\b", re.IGNORECASE)),
    ("lint-clean", re.compile(r"\blint (?:is )?clean\b", re.IGNORECASE)),
    ("build-succeeds", re.compile(r"\bbuild succeed", re.IGNORECASE)),
]

VERIFY_CMD = re.compile(
    r"\b(?:pytest|ruff|flake8|black|mypy|pyright|shellcheck"
    r"|npm test|pnpm test|bun test|go test|cargo test|make test"
    r"|uv run)\b"
)

USE_NOT = re.compile(
    r"\b(?:use|prefer)\s+([\w./-]+)[, ]+(?:not|rather than)\s+" r"([\w./-]+)",
    re.IGNORECASE,
)


def command_shape(command):
    """First two meaningful tokens of a shell command, e.g.
    'cd repo && git push origin main' -> 'git-push'. Leading
    'cd <path> &&' and 'VAR=value' prefixes carry no signal."""
    tokens = command.split()
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "cd" and i + 1 < len(tokens):
            i += 2
        elif re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            i += 1
        elif tok in ("&&", ";"):
            i += 1
        else:
            break
    out = []
    for tok in tokens[i:]:
        if tok.startswith("-") or "=" in tok:
            continue
        out.append(tok)
        if len(out) == 2:
            break
    return "-".join(out)[:60] if out else "?"


def call_shape(call, args):
    """Normalized shape used for retry-cluster fingerprints."""
    name = call.get("name") or "?"
    if name == "bash":
        return "bash:%s" % command_shape(str(args.get("command", "")))
    if name in ("read", "edit", "write"):
        return "%s:%s" % (name, args.get("path", "?"))
    return name


def correction_slug(text):
    """fingerprint slug for a user correction."""
    m = USE_NOT.search(text)
    if m:
        return "%s-not-%s" % (m.group(1), m.group(2))
    words = [w for w in re.findall(r"[a-z][a-z-]{3,}", text.lower())][:3]
    return "-".join(words)[:40] or "correction"


def walk(extract):
    """Flatten the arc into calls, results, users, and assistants with
    their arc positions. Tool results are paired with their calls by
    extract.py (result_bytes/result_error/result_id)."""
    arc = extract.get("arc", [])
    calls = []  # (pos, entry_id, call_dict, args_parsed)
    results = []  # (pos, result_id, result_dict)
    users = []  # (pos, entry_id, text)
    assistants = []  # (pos, entry_id, text, calls)
    for pos, e in enumerate(arc):
        kind = e.get("kind")
        if kind == "assistant":
            parsed_calls = []
            for tc in e.get("tool_calls", []):
                try:
                    args = json.loads(tc.get("args") or "{}")
                except json.JSONDecodeError:
                    args = {}
                calls.append((pos, e["id"], tc, args))
                parsed_calls.append((tc, args))
                if "result_id" in tc:
                    results.append(
                        (
                            pos,
                            tc["result_id"],
                            {
                                "id": tc["result_id"],
                                "call_id": tc.get("id"),
                                "tool": tc.get("name"),
                                "bytes": tc.get("result_bytes", 0),
                                "error": bool(tc.get("result_error")),
                            },
                        )
                    )
            assistants.append((pos, e["id"], e.get("text", ""), parsed_calls))
        elif kind == "user":
            users.append((pos, e["id"], e.get("text", "")))
    return arc, calls, results, users, assistants


def sig_error_rate(results):
    errors = [(p, i, r) for p, i, r in results if r.get("error")]
    if len(errors) < ERROR_MIN_COUNT or not results:
        return []
    if len(errors) / len(results) < ERROR_MIN_RATIO:
        return []
    counts = {}
    for _, _, r in errors:
        counts[r["tool"]] = counts.get(r["tool"], 0) + 1
    top = max(counts, key=lambda k: counts[k])
    return [
        {
            "signal": "error-rate",
            "fingerprint": "error-rate:%s" % top,
            "evidence": [i for _, i, _ in errors],
            "detail": "%d/%d tool results are errors; '%s' dominates"
            % (len(errors), len(results), top),
        }
    ]


def sig_retry_cluster(calls, results):
    """Same-shape calls repeated within a window, with at least one
    failing — the signature of a retry loop. Benign repetition is
    covered by repeat-command instead."""
    error_calls = {r.get("call_id") for _, _, r in results if r.get("error")}
    findings = []
    i = 0
    while i < len(calls):
        _, _, tc, args = calls[i]
        shape = call_shape(tc, args)
        cluster = [(i, calls[i])]
        j = i + 1
        while j < len(calls) and j < i + RETRY_WINDOW:
            _, _, tc2, args2 = calls[j]
            if call_shape(tc2, args2) == shape:
                cluster.append((j, calls[j]))
            j += 1
        if len(cluster) >= RETRY_MIN and any(
            c.get("id") in error_calls for _, (_, _, c, _) in cluster
        ):
            evidence = [tc["id"] for _, (_, _, tc, _) in cluster]
            findings.append(
                {
                    "signal": "retry-cluster",
                    "fingerprint": "retry-cluster:%s" % shape,
                    "evidence": evidence,
                    "detail": "%d calls of shape '%s' within %d calls"
                    % (len(cluster), shape, RETRY_WINDOW),
                }
            )
            i = cluster[-1][0] + 1
        else:
            i += 1
    return findings


def sig_oversized_unreferenced(arc, calls, results):
    findings = []
    by_id = {tc.get("id"): (pos, eid, args) for pos, eid, tc, args in calls}
    for pos, eid, r in results:
        if r.get("bytes", 0) < OVERSIZED_BYTES:
            continue
        call = by_id.get(r.get("call_id"))
        if call is None:
            continue
        _, _, args = call
        target = args.get("path") or args.get("command") or ""
        target = str(target)
        base = os.path.basename(target) if target else ""
        referenced = False
        for pos2, _, tc2, args2 in calls:
            if pos2 <= pos:
                continue
            if target and target in json.dumps(args2):
                referenced = True
                break
        if not referenced and base:
            for e in arc[pos + 1 :]:
                if e.get("kind") == "user" and base in e.get("text", ""):
                    referenced = True
                    break
        if not referenced:
            findings.append(
                {
                    "signal": "oversized-never-referenced",
                    "fingerprint": "oversized-read:%s"
                    % (base or target[:40] or "?"),
                    "evidence": [r.get("call_id"), eid],
                    "detail": "%d-byte result for '%s' never referenced "
                    "again" % (r["bytes"], target[:80]),
                }
            )
    return findings


def sig_reread(calls):
    counts = {}
    ids = {}
    for _, eid, tc, args in calls:
        name = tc.get("name")
        if name == "read":
            path = args.get("path")
        elif name == "bash" and str(args.get("command", "")).startswith(
            "cat "
        ):
            path = str(args["command"])[4:].strip()
        else:
            continue
        if not path:
            continue
        counts[path] = counts.get(path, 0) + 1
        ids.setdefault(path, []).append(tc.get("id"))
    return [
        {
            "signal": "re-read-file",
            "fingerprint": "re-read:%s" % path,
            "evidence": ids[path],
            "detail": "'%s' read %d times" % (path, counts[path]),
        }
        for path, n in counts.items()
        if n >= RE_READ_MIN
    ]


def sig_repeat_command(calls):
    counts = {}
    ids = {}
    for _, _, tc, args in calls:
        if tc.get("name") != "bash":
            continue
        shape = command_shape(str(args.get("command", "")))
        counts[shape] = counts.get(shape, 0) + 1
        ids.setdefault(shape, []).append(tc.get("id"))
    return [
        {
            "signal": "repeat-command",
            "fingerprint": "repeat-command:bash:%s" % shape,
            "evidence": ids[shape],
            "detail": "command shape '%s' run %d times"
            % (shape, counts[shape]),
        }
        for shape, n in counts.items()
        if n >= REPEAT_CMD_MIN
    ]


def sig_sequential(arc):
    """Consecutive assistant turns with a single read call each,
    distinct paths, nothing but tool results between them."""
    findings = []
    run = []
    for e in arc:
        if (
            e.get("kind") == "assistant"
            and len(e.get("tool_calls", [])) == 1
            and e["tool_calls"][0].get("name") == "read"
            and not e.get("text")
        ):
            tc = e["tool_calls"][0]
            try:
                path = json.loads(tc.get("args") or "{}").get("path")
            except json.JSONDecodeError:
                path = None
            prev_paths = [p for _, p in run]
            if path and path not in prev_paths:
                run.append((tc.get("id"), path))
                continue
        elif e.get("kind") == "tool_result":
            continue
        if len(run) >= SEQ_MIN:
            findings.append(
                {
                    "signal": "sequential-calls",
                    "fingerprint": "sequential-calls:read",
                    "evidence": [cid for cid, _ in run],
                    "detail": "%d independent reads issued one per turn"
                    % len(run),
                }
            )
        run = []
    if len(run) >= SEQ_MIN:
        findings.append(
            {
                "signal": "sequential-calls",
                "fingerprint": "sequential-calls:read",
                "evidence": [cid for cid, _ in run],
                "detail": "%d independent reads issued one per turn"
                % len(run),
            }
        )
    return findings


def sig_corrections(users):
    findings = []
    for _, eid, text in users:
        if any(p.search(text) for p in CORRECTION_PATTERNS):
            findings.append(
                {
                    "signal": "user-correction",
                    "fingerprint": "user-correction:%s"
                    % correction_slug(text),
                    "evidence": [eid],
                    "detail": text[:120],
                }
            )
    return findings


def sig_skipped_verification(arc, assistants, calls):
    findings = []
    call_positions = [(pos, tc, args) for pos, _, tc, args in calls]
    for pos, eid, text, _ in assistants:
        if not text:
            continue
        claim = next(
            (slug for slug, pat in CLAIM_PATTERNS if pat.search(text)), None
        )
        if claim is None:
            continue
        verified = False
        for cpos, tc, args in call_positions:
            if cpos <= pos:
                continue
            if any(e.get("kind") == "user" for e in arc[pos + 1 : cpos]):
                break
            if tc.get("name") == "bash" and VERIFY_CMD.search(
                str(args.get("command", ""))
            ):
                verified = True
                break
        if not verified:
            findings.append(
                {
                    "signal": "skipped-verification",
                    "fingerprint": "skipped-verification:%s" % claim,
                    "evidence": [eid],
                    "detail": "claim of success with no verification "
                    "command before the next user turn",
                }
            )
    return findings


def detect(extract, spotlight=False):
    arc, calls, results, users, assistants = walk(extract)
    signals = [
        sig_error_rate(results),
        sig_retry_cluster(calls, results),
        sig_oversized_unreferenced(arc, calls, results),
        sig_reread(calls),
        sig_repeat_command(calls),
        sig_sequential(arc),
        sig_corrections(users),
        sig_skipped_verification(arc, assistants, calls),
    ]
    findings = [f for group in signals for f in group]
    if spotlight:
        findings = [f for f in findings if f["signal"] not in SPOTLIGHT_SKIP]
    return findings


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "extract", nargs="?", help="extract JSON file, or '-' for stdin"
    )
    ap.add_argument("--index", help="batch index.ndjson to scan")
    ap.add_argument(
        "--spotlight",
        action="store_true",
        help="drop cluster/recurrence signals",
    )
    args = ap.parse_args()

    if args.index:
        findings = []
        with open(args.index, encoding="utf-8") as fh:
            for line in fh:
                try:
                    summary = json.loads(line)
                except json.JSONDecodeError:
                    continue
                for f in detect(summary, args.spotlight):
                    f["session_file"] = summary.get(
                        "session_file"
                    ) or summary.get("path")
                    findings.append(f)
        print(json.dumps(findings, indent=2, ensure_ascii=False))
        return 0

    if args.extract == "-":
        extract = json.load(sys.stdin)
    else:
        with open(args.extract, encoding="utf-8") as fh:
            extract = json.load(fh)
    print(
        json.dumps(
            detect(extract, args.spotlight), indent=2, ensure_ascii=False
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
