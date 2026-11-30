#!/usr/bin/env python3
"""Run extract.py + detect.py against the fixtures and compare the
observed fingerprint sets with expected-findings.json.

Usage:
  python3 run_fixtures.py              # per-fixture assertions
  python3 run_fixtures.py --stream     # plus the 50MB streaming test
  python3 run_fixtures.py --batch      # plus the 25-session batch test
  python3 run_fixtures.py --all
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(
    os.path.join(
        HERE, "..", "..", "..", "skills", "reviewing-agent-sessions", "scripts"
    )
)
EXTRACT = os.path.join(SCRIPTS, "extract.py")
DETECT = os.path.join(SCRIPTS, "detect.py")
EXPECTED = json.load(
    open(os.path.join(HERE, "expected-findings.json"), encoding="utf-8")
)

FAILURES = []


def run(cmd, **kwargs):
    return subprocess.run(
        [sys.executable] + cmd,
        capture_output=True,
        text=True,
        check=False,
        **kwargs,
    )


def extract_json(path):
    proc = run([EXTRACT, path])
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def fingerprints(path):
    proc = run([EXTRACT, path])
    assert proc.returncode == 0, proc.stderr
    det = run([DETECT, "-"], input=proc.stdout)
    assert det.returncode == 0, det.stderr
    return {f["fingerprint"] for f in json.loads(det.stdout)}


def check(name, ok, detail=""):
    status = "PASS" if ok else "FAIL"
    print("%s %s %s" % (status, name, detail))
    if not ok:
        FAILURES.append(name)


def per_fixture():
    for name, spec in sorted(EXPECTED.items()):
        path = os.path.join(HERE, name)
        expected = set(spec["fingerprints"])
        actual = fingerprints(path)
        check(
            name,
            expected == actual,
            "expected=%s actual=%s" % (sorted(expected), sorted(actual)),
        )
        a = spec.get("assertions", {})
        ex = extract_json(path)
        ex_text = json.dumps(ex)
        meta = ex["metadata"]
        if "compaction_count" in a:
            check(
                name + " compaction_count",
                meta["compaction_count"] == a["compaction_count"],
            )
        if "compacted_entries_min" in a:
            check(
                name + " compacted_entries",
                meta["compacted_entries"] >= a["compacted_entries_min"],
            )
        if "coverage_limit_contains" in a:
            check(
                name + " coverage limit",
                any(
                    a["coverage_limit_contains"] in lim
                    for lim in meta["coverage_limits"]
                ),
            )
        for secret in a.get("no_raw_secrets", []):
            check(
                name + " secret masked: %s" % secret[:24],
                secret not in ex_text,
            )
        kinds = a.get("masked_kinds", [])
        for kind in kinds:
            check(
                name + " mask kind %s" % kind, "[MASKED:%s]" % kind in ex_text
            )


def stream_test():
    """≥50MB transcript completes; extract stays small."""
    path = os.path.join(tempfile.mkdtemp(), "big.jsonl")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                {
                    "type": "session",
                    "version": 3,
                    "id": "big",
                    "timestamp": "2026-11-29",
                    "cwd": "/tmp",
                }
            )
            + "\n"
        )
        parent = None
        for i in range(40000):
            rec = {
                "type": "message",
                "id": "m%d" % i,
                "parentId": parent,
                "timestamp": "2026-11-29T10:00:00Z",
                "message": {
                    "role": "toolResult",
                    "toolCallId": "c%d" % i,
                    "toolName": "bash",
                    "content": [{"type": "text", "text": "y" * 1300}],
                    "isError": False,
                },
            }
            fh.write(json.dumps(rec) + "\n")
            parent = "m%d" % i
    size = os.path.getsize(path)
    proc = run([EXTRACT, path])
    check("stream 50MB completes", proc.returncode == 0, proc.stderr[:200])
    if proc.returncode == 0:
        out = len(proc.stdout.encode())
        check(
            "stream extract ≤30KB",
            out <= 30 * 1024,
            "input=%.1fMB output=%dB" % (size / 1e6, out),
        )
    os.unlink(path)


def batch_test():
    """Tier 0/1 over the 25-session corpus: incremental index and the
    recurring fingerprint present in 3 sessions."""
    index_dir = tempfile.mkdtemp()
    paths = sorted(
        os.path.join(HERE, "batch", p)
        for p in os.listdir(os.path.join(HERE, "batch"))
        if p.endswith(".jsonl")
    )
    proc = run([EXTRACT, "--index"] + paths + ["--store-dir", index_dir])
    check("batch index builds", proc.returncode == 0, proc.stderr[:200])
    info = json.loads(proc.stdout)
    check("batch index 25 sessions", info["total"] == 25, str(info))
    proc = run([EXTRACT, "--index"] + paths + ["--store-dir", index_dir])
    info = json.loads(proc.stdout)
    check(
        "batch index incremental", info["skipped_unchanged"] == 25, str(info)
    )
    sizes = [os.path.getsize(os.path.join(index_dir, "index.ndjson"))]
    line_bytes = sizes[0] / 25
    check(
        "batch record ~2-5KB", line_bytes <= 6 * 1024, "avg %.0fB" % line_bytes
    )
    det = run([DETECT, "--index", os.path.join(index_dir, "index.ndjson")])
    findings = json.loads(det.stdout)
    recurring = [
        f
        for f in findings
        if f["fingerprint"] == "retry-cluster:bash:npm-test"
    ]
    sessions = {f["session_file"] for f in recurring}
    check(
        "recurring fingerprint in 3 sessions",
        len(sessions) == 3,
        "found in %d" % len(sessions),
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stream", action="store_true")
    ap.add_argument("--batch", action="store_true")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()
    per_fixture()
    if args.stream or args.all:
        stream_test()
    if args.batch or args.all:
        batch_test()
    print("\n%d failure(s)" % len(FAILURES))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
