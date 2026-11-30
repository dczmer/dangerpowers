#!/usr/bin/env python3
"""Check-module applicability evaluation.

Each module is references/checks/<name>.md with a YAML frontmatter
header:

    ---
    check: spec-kit
    applies-when: test -d .specify || ls .github/skills/speckit-* 2>/dev/null
    ---

Predicate semantics: run via `sh -c` with cwd = repo root, 5-second
timeout, exit code 0 = applies. Predicates must be read-only
one-liners. Non-matching modules are never read by the agent.
"""

import argparse
import json
import os
import re
import subprocess
import sys

HEADER_RE = re.compile(r"\A---\s*\n(.*?)\n---", re.DOTALL)
FIELD_RE = re.compile(
    r"^check:\s*(?P<name>\S+)\s*$\n?"
    r"^applies-when:\s*(?P<predicate>.+?)\s*$",
    re.MULTILINE,
)

DEFAULT_CHECKS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "references",
    "checks",
)


def load_modules(checks_dir):
    """Parse every module header; returns [{name, predicate, file}]."""
    modules = []
    if not os.path.isdir(checks_dir):
        return modules
    for name in sorted(os.listdir(checks_dir)):
        if not name.endswith(".md"):
            continue
        path = os.path.join(checks_dir, name)
        with open(path, encoding="utf-8") as fh:
            text = fh.read(4096)
        header = HEADER_RE.search(text)
        if not header:
            continue
        m = FIELD_RE.search(header.group(1))
        if not m:
            print(
                "warning: %s has an unparseable check header" % path,
                file=sys.stderr,
            )
            continue
        modules.append(
            {
                "name": m.group("name"),
                "predicate": m.group("predicate"),
                "file": path,
            }
        )
    return modules


def applies(predicate, root):
    """Run one predicate via sh -c at the repo root, 5s timeout,
    exit 0 = applies. Timeout or error = does not apply."""
    try:
        proc = subprocess.run(
            ["sh", "-c", predicate],
            cwd=root,
            timeout=5,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return proc.returncode == 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--applicable",
        metavar="REPO_ROOT",
        help="print modules whose predicate matches",
    )
    ap.add_argument(
        "--list",
        action="store_true",
        help="print all modules and their predicates",
    )
    ap.add_argument("--checks-dir", default=DEFAULT_CHECKS_DIR)
    args = ap.parse_args()

    modules = load_modules(args.checks_dir)
    if args.list:
        print(json.dumps(modules, indent=2, ensure_ascii=False))
        return 0
    if args.applicable:
        root = os.path.abspath(args.applicable)
        matched = [m for m in modules if applies(m["predicate"], root)]
        print(json.dumps([m["name"] for m in matched], ensure_ascii=False))
        return 0
    ap.error("pass --applicable <repo-root> or --list")
    return 2


if __name__ == "__main__":
    sys.exit(main())
