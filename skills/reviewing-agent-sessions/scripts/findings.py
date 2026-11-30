#!/usr/bin/env python3
"""Findings store: append-only, event-sourced dedupe + status log.

Store: $AGENT_REFLECTION_HOME/<harness>/<project>/findings.jsonl
(default root ~/.local/share/agent-reflection; harness 'pi'; project =
basename of the project root cwd). Every state change appends a record;
a finding's current state is its latest record. Never re-propose a
fingerprint whose latest status is 'rejected'.

Subagents never write this store; only the main pass does.
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone

VALID_STATUSES = ("proposed", "accepted", "rejected", "deferred", "landed")


def default_store_dir(harness, project):
    root = os.environ.get(
        "AGENT_REFLECTION_HOME",
        os.path.expanduser("~/.local/share/agent-reflection"),
    )
    return os.path.join(root, harness, project)


def read_records(store_dir):
    path = os.path.join(store_dir, "findings.jsonl")
    records = []
    if not os.path.isfile(path):
        return records
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return records


def latest_by_fingerprint(records):
    latest = {}
    for rec in records:
        latest[rec["fingerprint"]] = rec
    return latest


def cmd_append(args, store_dir):
    if args.status not in VALID_STATUSES:
        print(
            "status must be one of %s" % ", ".join(VALID_STATUSES),
            file=sys.stderr,
        )
        return 2
    if not args.reason:
        print("--reason is required on every record", file=sys.stderr)
        return 2
    os.makedirs(store_dir, exist_ok=True)
    record = {
        "fingerprint": args.fingerprint,
        "kind": "status",
        "status": args.status,
        "reason": args.reason,
        "session_file": args.session_file,
        "evidence": args.evidence or [],
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "proposal_summary": args.summary,
    }
    path = os.path.join(store_dir, "findings.jsonl")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(json.dumps(record, ensure_ascii=False))
    return 0


def cmd_latest(args, store_dir):
    latest = latest_by_fingerprint(read_records(store_dir))
    rec = latest.get(args.fingerprint)
    if rec is None:
        print("no records for %s" % args.fingerprint, file=sys.stderr)
        return 1
    print(json.dumps(rec, indent=2, ensure_ascii=False))
    return 0


def cmd_list(args, store_dir):
    latest = latest_by_fingerprint(read_records(store_dir))
    out = sorted(latest.values(), key=lambda r: r.get("timestamp") or "")
    if args.status:
        out = [r for r in out if r["status"] == args.status]
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def cmd_fingerprints(store_dir):
    latest = latest_by_fingerprint(read_records(store_dir))
    print(
        json.dumps(
            {fp: rec["status"] for fp, rec in sorted(latest.items())},
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--harness", default="pi")
    ap.add_argument(
        "--project", default=os.path.basename(os.getcwd()) or "unknown"
    )
    ap.add_argument("--store-dir", help="override the store directory")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("append")
    p.add_argument("--fingerprint", required=True)
    p.add_argument("--status", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--session-file")
    p.add_argument("--evidence", nargs="*", default=[])
    p.add_argument("--summary")

    p = sub.add_parser("latest")
    p.add_argument("fingerprint")

    p = sub.add_parser("list")
    p.add_argument("--status")

    sub.add_parser("fingerprints")
    args = ap.parse_args()

    store_dir = args.store_dir or default_store_dir(args.harness, args.project)
    if args.command == "append":
        return cmd_append(args, store_dir)
    if args.command == "latest":
        return cmd_latest(args, store_dir)
    if args.command == "list":
        return cmd_list(args, store_dir)
    return cmd_fingerprints(store_dir)


if __name__ == "__main__":
    sys.exit(main())
