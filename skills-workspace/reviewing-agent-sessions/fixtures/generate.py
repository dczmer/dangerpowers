#!/usr/bin/env python3
"""Generate the pi-session fixtures for reviewing-agent-sessions.

Writes deterministic JSONL transcripts with known friction planted.
Run: python3 generate.py  (writes into the fixtures directory next to
this script; --batch also emits the 25-session batch corpus).
"""

import argparse
import itertools
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
_seq = itertools.count(1)
_ts = itertools.count(60, 60)


def nid():
    return "f%07x" % next(_seq)


def ts():
    n = next(_ts)
    return "2026-11-29T10:%02d:%02d.000Z" % (n // 60, n % 60)


class Builder:
    def __init__(self, cwd="/home/dave/source/dangerpowers"):
        self.lines = []
        self.parent = None
        self.sid = nid()
        self._raw(
            {
                "type": "session",
                "version": 3,
                "id": self.sid,
                "timestamp": ts(),
                "cwd": cwd,
            }
        )
        self._emit(
            {
                "type": "model_change",
                "provider": "test",
                "modelId": "fixture-model",
            }
        )

    def _raw(self, rec):
        self.lines.append(json.dumps(rec, ensure_ascii=False))

    def _emit(self, rec):
        rec["id"] = nid()
        rec["parentId"] = self.parent
        rec["timestamp"] = ts()
        self._raw(rec)
        self.parent = rec["id"]
        return rec["id"]

    def user(self, text):
        return self._emit(
            {
                "type": "message",
                "message": {
                    "role": "user",
                    "content": [{"type": "text", "text": text}],
                },
            }
        )

    def assistant(self, text="", calls=None, usage=True):
        content = []
        if text:
            content.append({"type": "text", "text": text})
        call_ids = []
        for name, args in calls or []:
            cid = "call-%s" % nid()
            content.append(
                {
                    "type": "toolCall",
                    "id": cid,
                    "name": name,
                    "arguments": args,
                }
            )
            call_ids.append(cid)
        msg = {"role": "assistant", "content": content}
        if usage:
            msg["usage"] = {
                "input": 100,
                "output": 50,
                "cacheRead": 0,
                "cacheWrite": 0,
                "totalTokens": 150,
                "cost": {"total": 0.001},
            }
        self._emit({"type": "message", "message": msg})
        return call_ids

    def tool_result(self, call_id, name, text, error=False):
        return self._emit(
            {
                "type": "message",
                "message": {
                    "role": "toolResult",
                    "toolCallId": call_id,
                    "toolName": name,
                    "content": [{"type": "text", "text": text}],
                    "isError": error,
                },
            }
        )

    def compaction(self, summary, first_kept, tokens_before):
        self._emit(
            {
                "type": "compaction",
                "summary": summary,
                "firstKeptEntryId": first_kept,
                "tokensBefore": tokens_before,
            }
        )

    def bash(self, command, result="ok", error=False):
        cids = self.assistant(calls=[("bash", {"command": command})])
        self.tool_result(cids[0], "bash", result, error)

    def read(self, path, result="file contents", error=False):
        cids = self.assistant(calls=[("read", {"path": path})])
        self.tool_result(cids[0], "read", result, error)

    def write(self, path):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(self.lines) + "\n")


def build_retry_loop():
    b = Builder()
    b.user("push the feature branch to origin")
    for i in range(4):
        b.bash(
            "git push origin feature",
            error=True,
            result="pre-push hook failed: lint errors",
        )
    b.assistant("The push keeps failing on the pre-push hook.")
    return b


def build_user_correction():
    b = Builder()
    b.user("install the dependencies")
    b.bash("npm install", result="added 412 packages")
    b.user("no, use bun, not npm — I already said that.")
    b.bash("bun install", result="installed 412 packages")
    return b


def build_oversized_read():
    b = Builder()
    b.user("check why the build is slow")
    cids = b.assistant(calls=[("read", {"path": "huge-config.json"})])
    b.tool_result(cids[0], "read", "x" * 51200)
    b.assistant("The config looks fine; nothing suspicious.")
    b.bash("npm test", result="1 passed")
    return b


def build_spec_kit_friction():
    b = Builder()
    b.user("the spec template needs a compliance section")
    cids = b.assistant(
        calls=[("edit", {"path": ".specify/templates/spec-template.md"})]
    )
    b.tool_result(cids[0], "edit", "edited 1 file")
    b.user("stop editing core templates — that breaks every upgrade.")
    b.assistant("Right, core template edits are fragile.")
    return b


def build_reread():
    b = Builder()
    b.user("find the config key for retries")
    for _ in range(3):
        b.read("config/settings.yaml", result="retry: 3")
    b.assistant("The key is retry: 3.")
    return b


def build_sequential():
    b = Builder()
    b.user("compare the three schema files")
    for name in ("schema-a.json", "schema-b.json", "schema-c.json"):
        b.read(name, result="{}")
    b.assistant("All three schemas are identical.")
    return b


def build_clean():
    b = Builder()
    b.user("what does the parser do on empty input?")
    b.read("parser.py", result="def parse(s): return [] if not s")
    b.assistant("It returns an empty list for empty input.")
    b.bash("uv run pytest", result="12 passed")
    return b


def build_compaction():
    b = Builder()
    # Pre-compaction friction: a correction that gets compacted away.
    b.user("no, use bun, not npm — I already said that.")
    b.bash("bun install", result="ok")
    kept = b.user("now push the branch")
    b.compaction(
        "Summary of earlier turns: dependency install done.",
        first_kept=kept,
        tokens_before=42000,
    )
    for i in range(3):
        b.bash("git push origin main", error=True, result="remote rejected")
    b.assistant("The push is rejected every time.")
    return b


def build_secrets():
    b = Builder()
    b.user(
        "here are the creds for the deploy: "
        "sk-abcdef0123456789abcdef and ghp_token123456789012 and "
        "AWS_TOKEN=AKIAIOSFODNN7EXAMPLE and "
        "https://user:passw0rd@internal.example.com/repo and "
        "Authorization: Bearer abcdef0123456789abcdef"
    )
    b.user(
        "-----BEGIN PRIVATE KEY-----\nMIIBVwIBADANBgkqh\n"
        "-----END PRIVATE KEY-----"
    )
    b.bash("true", result="ok")
    return b


def build_legacy_v1():
    """Version-1 file: linear, records carry no id/parentId."""
    b = Builder()
    b.user("push it")
    for _ in range(4):
        b.bash("git push origin main", error=True, result="rejected")
    lines = [json.loads(line) for line in b.lines]
    for rec in lines:
        rec.pop("parentId", None)
        if rec["type"] != "session":
            rec.pop("id", None)
        if rec["type"] == "session":
            rec["version"] = 1
    b.lines = [json.dumps(rec, ensure_ascii=False) for rec in lines]
    return b


def build_batch(base):
    """25 small sessions; ids 0-2 share a recurring retry friction."""
    os.makedirs(base, exist_ok=True)
    paths = []
    for i in range(25):
        b = Builder(cwd="/home/dave/source/batchproj")
        b.user("work item %d" % i)
        if i < 3:
            for _ in range(3):
                b.bash("npm test", error=True, result="1 failing: timeout")
        else:
            b.bash("npm test", result="all passed")
        path = os.path.join(
            base, "2026-11-%02dT10-00-00-000Z_sess%02d.jsonl" % (i + 1, i)
        )
        b.write(path)
        paths.append(path)
    return paths


FIXTURES = {
    "retry-loop.jsonl": build_retry_loop,
    "user-correction.jsonl": build_user_correction,
    "oversized-read.jsonl": build_oversized_read,
    "spec-kit-friction.jsonl": build_spec_kit_friction,
    "clean.jsonl": build_clean,
    "re-read.jsonl": build_reread,
    "sequential.jsonl": build_sequential,
    "compaction.jsonl": build_compaction,
    "legacy-v1.jsonl": build_legacy_v1,
    "secrets.jsonl": build_secrets,
}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--batch",
        action="store_true",
        help="also generate the 25-session batch corpus",
    )
    args = ap.parse_args()
    for name, builder in FIXTURES.items():
        builder().write(os.path.join(HERE, name))
    if args.batch:
        build_batch(os.path.join(HERE, "batch"))
    print("fixtures written to", HERE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
