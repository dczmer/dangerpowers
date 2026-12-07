#!/usr/bin/env python3
"""tasks.py — zero-dependency markdown task tracker CLI.

Single file, Python 3 standard library only. Tasks live as flat markdown
files with YAML frontmatter in a project-local artifacts dir; this script
is the only writer of frontmatter.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, Optional, Union

YamlValue = Union[str, list]

# The config lives inside the default artifacts dir: tasks/tasks.yaml.
CONFIG_NAME = "tasks.yaml"
LEGACY_CONFIG_NAME = ".tasks.yaml"
DEFAULT_ARTIFACTS_DIR = "tasks"
MAX_TASK_NUMBER = 999
# The number is the durable identifier, so the slug gets a sane cap.
MAX_SLUG_LENGTH = 30

_TASK_FILE_RE = re.compile(r"^(\d{3})_[A-Za-z0-9\-_]+\.md$")

# Non-task entries allowed inside the artifacts dir: the installed CLI,
# the config, and the bundled templates dir. `validate` ignores them;
# ID resolution and grep never treat them as tasks.
NON_TASK_ENTRIES = ("tasks.py", "tasks.yaml", "templates")
_SLUG_RUN_RE = re.compile(r"[^a-z0-9\-_]+")
_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9\-_]*):(.*)$")
_ESCAPES = {"\\": "\\", '"': '"', "n": "\n", "t": "\t"}
# Template placeholders, e.g. ``{{date}}``. Whitespace between the
# braces and inside them is allowed so a formatter that rewrites
# ``{{date}}`` to ``{ { date } }`` (prettier does this to frontmatter)
# does not break filling.
_PLACEHOLDER_RE = re.compile(r"\{\s*\{\s*(title|author|date|parent)\s*\}\s*\}")

# Canonical task templates, embedded so an installed copy can restore
# pristine templates even when run from the install location — there the
# on-disk templates may be the only copy, and a formatter or hand edit
# may have altered them. Kept in sync with templates/ by tests.
_BUNDLED_TEMPLATES = {
    "bug.md": """---
title: "{{title}}"
type: bug
state: open
author: "{{author}}"
created: {{date}}
updated: {{date}}
---

# {{title}}

## Summary
<!-- 2–3 sentences: what is broken. Symptom-first, not a hypothesis. -->

## Steps to Reproduce
<!-- Numbered, one atomic action each, from a known state. Minimal. -->
1.

## Expected Behavior

## Actual Behavior
<!-- Exact error messages quoted verbatim, not paraphrased. -->

## Environment
<!-- Version/commit, OS, config, data condition — whatever could matter. -->

## Evidence
<!-- Logs, screenshots, request IDs. Omit section if none. -->

## Open Questions
<!-- Anything unverifiable. Omit section if none. -->

## Links
""",
    "subtask.md": """---
title: "{{title}}"
type: subtask
state: open
author: "{{author}}"
created: {{date}}
updated: {{date}}
parent: "{{parent}}"
---

# {{title}}

## Description
<!-- One chunk of the parent's work. -->

## Definition of Done
- [ ]

## Links
""",
    "task.md": """---
title: "{{title}}"
type: task
state: open
author: "{{author}}"
created: {{date}}
updated: {{date}}
---

# {{title}}

## Why
<!-- Context: why this work, how it fits the bigger picture. -->

## How
<!-- Proposed approach: files, interfaces, alternatives considered. -->

## Definition of Done
<!-- Bulleted, checkable. >3 bullets → consider splitting the task. -->
- [ ]

## Links
<!-- RELATED TO: / DUPLICATES: / DEPENDS ON: / INVALIDATES: + filenames -->
""",
}

# Canonical frontmatter key order: required fields first, then optionals.
CANONICAL_ORDER = (
    "title",
    "type",
    "state",
    "author",
    "created",
    "updated",
    "parent",
    "reason",
    "priority",
    "tags",
)


class TasksError(Exception):
    """Fatal user-facing error; exit 1, printed with a prefix."""


class YamlError(TasksError):
    """Input outside the supported flat-YAML subset."""


# --------------------------------------------------------------------- #
# Flat YAML subset parser/emitter                                 #
# --------------------------------------------------------------------- #


def _strip_comment(line: str) -> str:
    """Cut a trailing ``#`` comment that is not inside quotes."""
    in_single = False
    in_double = False
    i = 0
    while i < len(line):
        ch = line[i]
        if in_double:
            if ch == "\\":
                i += 2
                continue
            in_double = ch != '"'
        elif in_single:
            in_single = ch != "'"
        elif ch == '"':
            in_double = True
        elif ch == "'":
            in_single = True
        elif ch == "#":
            return line[:i]
        i += 1
    return line


def parse_yaml_subset(text: str) -> dict:
    """Parse flat ``key: value`` pairs (flat YAML subset).

    Supports plain/single/double-quoted scalars, inline lists, and ``#``
    comments outside quotes. Rejects nesting, indented lines, duplicate
    keys, and unterminated quotes with :class:`YamlError`.
    """
    result: dict = {}
    for lineno, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped == "---":
            continue
        if raw[0] in (" ", "\t"):
            raise YamlError(
                f"line {lineno}: nested/indented YAML is not supported"
            )
        line = _strip_comment(raw).strip()
        if not line or line == "---":
            continue
        match = _KEY_RE.match(line)
        if match is None:
            raise YamlError(
                f"line {lineno}: expected 'key: value', got: {line!r}"
            )
        key, raw_value = match.group(1), match.group(2).strip()
        if key in result:
            raise YamlError(f"line {lineno}: duplicate key: {key}")
        result[key] = _parse_value(raw_value, lineno)
    return result


def _parse_value(text: str, lineno: int) -> YamlValue:
    if text == "":
        return ""
    if text.startswith('"'):
        return _parse_double_quoted(text, lineno)
    if text.startswith("'"):
        return _parse_single_quoted(text, lineno)
    if text.startswith("["):
        return _parse_inline_list(text, lineno)
    if text.startswith("]"):
        raise YamlError(f"line {lineno}: malformed inline list: {text!r}")
    return text


def _parse_double_quoted(text: str, lineno: int) -> str:
    if len(text) < 2 or not text.endswith('"'):
        raise YamlError(f"line {lineno}: unterminated double-quoted string")
    inner = text[1:-1]
    out = []
    i = 0
    while i < len(inner):
        ch = inner[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        i += 1
        if i >= len(inner) or inner[i] not in _ESCAPES:
            raise YamlError(
                f"line {lineno}: bad escape in double-quoted string"
            )
        out.append(_ESCAPES[inner[i]])
        i += 1
    return "".join(out)


def _parse_single_quoted(text: str, lineno: int) -> str:
    if len(text) < 2 or not text.endswith("'"):
        raise YamlError(f"line {lineno}: unterminated single-quoted string")
    return text[1:-1].replace("''", "'")


def _parse_inline_list(text: str, lineno: int) -> list:
    if len(text) < 2 or not text.endswith("]"):
        raise YamlError(f"line {lineno}: unterminated inline list")
    inner = text[1:-1].strip()
    if not inner:
        return []
    items = []
    for part in _split_list_items(inner, lineno):
        item = part.strip()
        if item.startswith('"'):
            items.append(_parse_double_quoted(item, lineno))
        elif item.startswith("'"):
            items.append(_parse_single_quoted(item, lineno))
        else:
            items.append(item)
    return items


def _split_list_items(inner: str, lineno: int) -> list:
    """Split on commas outside quotes."""
    parts = []
    start = 0
    in_single = False
    in_double = False
    i = 0
    while i < len(inner):
        ch = inner[i]
        if in_double:
            if ch == "\\":
                i += 2
                continue
            in_double = ch != '"'
        elif in_single:
            in_single = ch != "'"
        elif ch == '"':
            in_double = True
        elif ch == "'":
            in_single = True
        elif ch == ",":
            parts.append(inner[start:i])
            start = i + 1
        i += 1
    if in_single or in_double:
        raise YamlError(f"line {lineno}: unterminated quote in inline list")
    parts.append(inner[start:])
    return parts


def _needs_quoting(value: str) -> bool:
    """Quote only when a plain scalar would parse ambiguously (locked)."""
    if value == "" or value != value.strip():
        return True
    if value[0] in "'\"":
        return True
    return any(ch in value for ch in (":", "#", "[", "]"))


def _quote(value: str) -> str:
    if not _needs_quoting(value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def emit_yaml(fields: dict) -> str:
    """Emit normalized flat YAML: one key per line, canonical key order."""
    keys = [key for key in CANONICAL_ORDER if key in fields]
    keys += sorted(key for key in fields if key not in CANONICAL_ORDER)
    lines = []
    for key in keys:
        value = fields[key]
        if isinstance(value, list):
            rendered = ", ".join(_quote(item) for item in value)
            lines.append(f"{key}: [{rendered}]")
        else:
            lines.append(f"{key}: {_quote(value)}")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------- #
# Config discovery                                                #
# --------------------------------------------------------------------- #


@dataclass
class Config:
    """Resolved runtime configuration."""

    # tasks/tasks.yaml location; None when defaults are used
    path: Optional[Path]
    artifacts_dir: Path  # absolute
    author: Optional[str]  # from the config file only


def discover_config(
    config_flag: Optional[str],
    dir_flag: Optional[str],
    cwd: Path,
) -> Config:
    """Resolve config: flag → upward walk for .tasks.yaml → defaults."""
    cfg_path: Optional[Path] = None
    base = cwd
    if config_flag is not None:
        cfg_path = Path(config_flag)
        if not cfg_path.is_file():
            raise TasksError(f"config file not found: {cfg_path}")
        base = cfg_path.resolve().parent
    else:
        for directory in (cwd, *cwd.parents):
            candidate = directory / DEFAULT_ARTIFACTS_DIR / CONFIG_NAME
            if candidate.is_file():
                cfg_path = candidate
                base = directory
                break
    author: Optional[str] = None
    if cfg_path is not None:
        data = parse_yaml_subset(cfg_path.read_text(encoding="utf-8"))
        raw_dir = data.get("artifacts_dir", DEFAULT_ARTIFACTS_DIR)
        if not isinstance(raw_dir, str):
            raise TasksError(
                f"{cfg_path}: artifacts_dir must be a plain string"
            )
        artifacts_dir = base / raw_dir
        raw_author = data.get("author")
        if isinstance(raw_author, str) and raw_author.strip():
            author = raw_author.strip()
    else:
        artifacts_dir = cwd / DEFAULT_ARTIFACTS_DIR
    if dir_flag is not None:
        override = Path(dir_flag)
        artifacts_dir = override if override.is_absolute() else cwd / override
    return Config(
        path=cfg_path,
        artifacts_dir=artifacts_dir.resolve(),
        author=author,
    )


# --------------------------------------------------------------------- #
# Author resolution                                               #
# --------------------------------------------------------------------- #


def _git_config_user_name(cwd: Path) -> Optional[str]:
    try:
        proc = subprocess.run(
            ["git", "config", "user.name"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    name = proc.stdout.strip()
    return name or None


def resolve_author(
    flag_author: Optional[str],
    cfg_author: Optional[str],
    cwd: Path,
) -> str:
    """Author chain: --author → config author → git config → $USER."""
    if flag_author and flag_author.strip():
        return flag_author.strip()
    if cfg_author:
        return cfg_author
    git_name = _git_config_user_name(cwd)
    if git_name:
        return git_name
    env_user = os.environ.get("USER", "").strip()
    if env_user:
        return env_user
    raise TasksError("could not determine author; pass --author NAME")


# --------------------------------------------------------------------- #
# Slug + numbering                                                #
# --------------------------------------------------------------------- #


def slugify(title: str) -> str:
    """Lowercase slug, capped at MAX_SLUG_LENGTH chars.

    Runs outside [a-z0-9-_] collapse to one '-'; the cap may cut a run,
    and a trailing '-' left by truncation is stripped. The task number
    is the durable identifier, so a long title never yields a long name.
    """
    slug = _SLUG_RUN_RE.sub("-", title.lower()).strip("-")
    return slug[:MAX_SLUG_LENGTH].rstrip("-")


def task_numbers(artifacts_dir: Path) -> list:
    """Numbers of files matching NNN_slug.md; missing dir → empty."""
    if not artifacts_dir.is_dir():
        return []
    numbers = []
    for entry in artifacts_dir.iterdir():
        match = _TASK_FILE_RE.match(entry.name)
        if match is not None:
            numbers.append(int(match.group(1)))
    return numbers


def next_number(artifacts_dir: Path) -> int:
    """Max existing number + 1; gaps are never backfilled."""
    number = max(task_numbers(artifacts_dir), default=0) + 1
    if number > MAX_TASK_NUMBER:
        raise TasksError(
            f"task numbers exhausted (>999) in {artifacts_dir}; "
            "this project has outgrown the tool"
        )
    return number


# --------------------------------------------------------------------- #
# ID resolution                                                   #
# --------------------------------------------------------------------- #


def resolve_id(artifacts_dir: Path, arg: str) -> Path:
    """Resolve a task reference: exact filename, 3-digit number (with an
    optional lowercase letter suffix, e.g. ``082a``), or unique filename
    prefix. Ambiguous or unknown references raise TasksError.

    Suffix tolerance is safe because :data:`_TASK_FILE_RE` only matches
    ``NNN_…`` files, so ``082a`` can never be a real filename prefix;
    it resolves by the 3-digit number alone."""
    if not artifacts_dir.is_dir():
        raise TasksError(
            f"artifacts dir not found: {artifacts_dir} "
            "(run './tasks/tasks.py init'?)"
        )
    direct = artifacts_dir / arg
    if direct.is_file() and direct.name not in NON_TASK_ENTRIES:
        return direct
    names = sorted(
        p.name
        for p in artifacts_dir.iterdir()
        if p.is_file() and p.name not in NON_TASK_ENTRIES
    )
    number_match = re.fullmatch(r"(\d{3})[a-z]?", arg)
    if number_match is not None:
        number = number_match.group(1)
        matches = [name for name in names if name.startswith(number + "_")]
        if len(matches) == 1:
            return artifacts_dir / matches[0]
        if not matches:
            raise TasksError(
                f"no task file with number {number} in {artifacts_dir}"
            )
        raise TasksError(
            f"ambiguous task number {number}: {', '.join(matches)}"
        )
    matches = [name for name in names if name.startswith(arg)]
    if len(matches) == 1:
        return artifacts_dir / matches[0]
    if len(matches) > 1:
        raise TasksError(
            f"ambiguous id {arg!r}; matches: {', '.join(matches)}"
        )
    raise TasksError(f"no task file matching {arg!r} in {artifacts_dir}")


# --------------------------------------------------------------------- #
# Task file IO: frontmatter + verbatim body                           #
# --------------------------------------------------------------------- #

STATES = ("draft", "open", "in-progress", "complete", "invalid")
# Terminal states close a task: a checklist row ticks on either, so an
# `invalid` subtask never dangles unticked forever.
TERMINAL_STATES = ("complete", "invalid")
TYPES = ("task", "bug", "subtask")
PARENT_TYPES = ("task", "bug")
PRIORITIES = ("low", "medium", "high")

# Shared by `new`, `set-state`, `set`, and `validate` so the warning
# wording matches across all paths.
WARNING_INVALID_NO_REASON = "state is 'invalid' but no reason given"

_FIELD_ENUMS = {"type": TYPES, "state": STATES, "priority": PRIORITIES}
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

# Parents carry a generated checklist of their subtasks, kept in a
# level-2 section of the body. The subtask files stay authoritative;
# every CLI write that can change the set resyncs the affected parents.
SUBTASKS_HEADING = "## Subtasks"
_SUBTASK_LINE_RE = re.compile(
    r"^\s*-\s+\[( |x|X)\]\s+(\d{3}_[A-Za-z0-9\-_]+\.md)\b"
)
# Filename and title are separated by an em dash; splitting on the first
# occurrence keeps titles that contain a dash intact.
_SUBTASK_TITLE_SEP = " \u2014 "

# Link tokens are exact, uppercase, with a colon, at line start or after
# a markdown list bullet; targets are comma- or space-separated filenames.
LINK_TOKENS = ("RELATED TO", "DEPENDS ON", "DUPLICATES", "INVALIDATES")
_LINK_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s+)?(RELATED TO|DEPENDS ON|DUPLICATES|INVALIDATES):(.*)$"
)


def _load_template(artifacts_dir: Path, kind: str):
    """Return ``(text, name)`` for a task template.

    Lookup chain: ``templates/`` inside the artifacts dir (installed
    layout), ``templates/`` bundled next to this script, then
    ``templates/`` next to the skill copy (when run from ``scripts/``).
    """
    candidates = (
        artifacts_dir / "templates" / f"{kind}.md",
        Path(__file__).resolve().parent / "templates" / f"{kind}.md",
        Path(__file__).resolve().parents[1] / "templates" / f"{kind}.md",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8"), candidate.name
    raise TasksError(
        f"template not found: {kind}.md (run './tasks/tasks.py init'?"
        " to install the templates)"
    )


def _today() -> str:
    """Local date, YYYY-MM-DD."""
    # Spec requires the *local* date; a tz-aware UTC date could differ near
    # midnight, so naive local is intentional here.
    return datetime.date.today().isoformat()  # noqa: DTZ011


def _warn(message: str) -> None:
    print(f"tasks.py: warning: {message}", file=sys.stderr)


def _is_date(value: object) -> bool:
    """True for real calendar dates in YYYY-MM-DD form (string only)."""
    if not isinstance(value, str) or _DATE_RE.fullmatch(value) is None:
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _validate_date(field: str, value: str) -> None:
    """Dates are YYYY-MM-DD and must be real calendar dates."""
    if _DATE_RE.fullmatch(value) is None:
        raise TasksError(f"{field} must be a date in YYYY-MM-DD form")
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        raise TasksError(f"{field} is not a valid date: {value}") from None


def scan_links(body: str) -> list:
    """Find link relationships in a task body.

    Returns ``[(token, [targets])]`` for each matching line; a trailing
    ``#`` comment on the line is ignored (filenames cannot contain it).
    """
    found = []
    for line in body.splitlines():
        match = _LINK_LINE_RE.match(line)
        if match is None:
            continue
        targets = []
        for token in re.split(r"[\s,]+", match.group(2).strip()):
            if not token or token.startswith("#"):
                break
            targets.append(token)
        found.append((match.group(1), targets))
    return found


def _validate_parent_file(artifacts_dir: Path, parent_name: str) -> None:
    """A parent must exist and be a task or bug, not a subtask."""
    parent_path = artifacts_dir / parent_name
    if not parent_path.is_file():
        raise TasksError(f"parent file not found: {parent_name}")
    parent_fields, _ = read_task(parent_path)
    parent_type = parent_fields.get("type")
    if parent_type not in PARENT_TYPES:
        raise TasksError(
            f"parent {parent_name} has type {parent_type!r}; "
            "parents must be task or bug"
        )


def _warn_if_invalid_without_reason(fields: dict) -> None:
    if fields.get("state") == "invalid" and not fields.get("reason"):
        _warn(WARNING_INVALID_NO_REASON)


def parse_task(text: str, name: str):
    """Split a task file into (fields, body); body is preserved verbatim."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        raise TasksError(f"{name}: missing frontmatter opening '---'")
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise TasksError(f"{name}: missing frontmatter closing '---'")
    fields = parse_yaml_subset("\n".join(lines[1:end]))
    body = "\n".join(lines[end + 1 :])
    return fields, body


def render_task(fields: dict, body: str) -> str:
    return "---\n" + emit_yaml(fields) + "---\n" + body


def read_task(path: Path):
    return parse_task(path.read_text(encoding="utf-8"), path.name)


def _load_config(args: argparse.Namespace) -> Config:
    # getattr fallback: subparser flags use SUPPRESS defaults, so the
    # attributes exist only via the main parser (belt and braces).
    return discover_config(
        getattr(args, "config", None),
        getattr(args, "dir", None),
        args.cwd,
    )


def _require_artifacts_dir(cfg: Config) -> Path:
    """Read commands fail clearly when the artifacts dir is missing."""
    if not cfg.artifacts_dir.is_dir():
        raise TasksError(
            f"artifacts dir not found: {cfg.artifacts_dir} "
            "(run './tasks/tasks.py init'?)"
        )
    return cfg.artifacts_dir


# --------------------------------------------------------------------- #
# Subtasks checklist (generated on the parent)                          #
# --------------------------------------------------------------------- #


def _section_span(lines: list, heading: str) -> Optional[tuple]:
    """Locate a level-2 section: ``(heading line, first line after it)``.

    The section runs to the next ``## `` heading or the end of the body.
    """
    start = None
    for index, line in enumerate(lines):
        if line.strip() == heading:
            start = index
            break
    if start is None:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].startswith("## "):
            end = index
            break
    return start, end


def has_subtasks_section(body: str) -> bool:
    return _section_span(body.split("\n"), SUBTASKS_HEADING) is not None


def parse_subtasks_section(body: str) -> list:
    """Parse the ``## Subtasks`` checklist into ``[(filename, ticked)]``.

    Entries keep file order; duplicates and ordering are left for
    :func:`_subtask_checklist_issues` to report. An absent section yields
    an empty list.
    """
    lines = body.split("\n")
    span = _section_span(lines, SUBTASKS_HEADING)
    if span is None:
        return []
    entries = []
    for line in lines[span[0] + 1 : span[1]]:
        match = _SUBTASK_LINE_RE.match(line)
        if match is not None:
            entries.append((match.group(2), match.group(1) in "xX"))
    return entries


def _ticked(state: str) -> bool:
    """Whether a subtask in ``state`` earns a ticked checklist row."""
    return state in TERMINAL_STATES


def render_subtasks_section(entries: list) -> list:
    """Render the checklist lines for ``[(filename, title, state)]``.

    A row is ticked when the subtask is terminal (``complete`` or
    ``invalid``); see :func:`_ticked`, the shared tick decision.
    """
    lines = [SUBTASKS_HEADING]
    for name, title, state in entries:
        box = "x" if _ticked(state) else " "
        lines.append(f"- [{box}] {name}{_SUBTASK_TITLE_SEP}{title}")
    return lines


def rewrite_subtasks_section(body: str, entries: list) -> str:
    """Replace the ``## Subtasks`` checklist in ``body``.

    No entries removes the section entirely; a task without one gets it
    inserted before ``## Links`` (or appended when there is no Links
    section). The rest of the body is left alone.
    """
    lines = body.split("\n")
    section = render_subtasks_section(entries)
    span = _section_span(lines, SUBTASKS_HEADING)
    if span is not None:
        replacement = section + [""] if entries else []
        lines[span[0] : span[1]] = replacement
        return "\n".join(lines)
    if not entries:
        return body
    for index, line in enumerate(lines):
        if line.startswith("## Links"):
            lines[index:index] = section + [""]
            return "\n".join(lines)
    while lines and not lines[-1].strip():
        lines.pop()
    lines.extend(section)
    lines.append("")
    return "\n".join(lines)


def _parent_subtask_entries(artifacts_dir: Path, parent_name: str) -> list:
    """Subtasks pointing at ``parent_name``: ``[(name, title, state)]``.

    Sorted by filename, which is number order. Unparseable files are
    skipped: ``validate`` reports them on their own.
    """
    entries = []
    for path in sorted(artifacts_dir.iterdir()):
        if _TASK_FILE_RE.match(path.name) is None:
            continue
        try:
            fields, _ = read_task(path)
        except TasksError:
            continue
        if fields.get("type") != "subtask":
            continue
        if fields.get("parent") != parent_name:
            continue
        entries.append(
            (
                path.name,
                str(fields.get("title", "")),
                str(fields.get("state", "")),
            )
        )
    return entries


def _sync_parent_subtasks(
    artifacts_dir: Path, parent_name: str
) -> Optional[Path]:
    """Rewrite a parent's ``## Subtasks`` checklist from the corpus.

    The subtask files are the source of truth; the checklist is a view
    of them. Returns the rewritten path, or ``None`` when nothing
    changed or ``parent_name`` is not a task/bug.
    """
    parent_path = artifacts_dir / parent_name
    if _TASK_FILE_RE.match(parent_name) is None or not parent_path.is_file():
        return None
    fields, body = read_task(parent_path)
    if fields.get("type") not in PARENT_TYPES:
        return None
    entries = _parent_subtask_entries(artifacts_dir, parent_name)
    new_body = rewrite_subtasks_section(body, entries)
    if new_body == body:
        return None
    fields["updated"] = _today()
    parent_path.write_text(render_task(fields, new_body), encoding="utf-8")
    return parent_path


def _sync_parents(artifacts_dir: Path, names) -> None:
    """Resync each named parent, ignoring empty/None names."""
    for name in sorted({n for n in names if isinstance(n, str) and n}):
        _sync_parent_subtasks(artifacts_dir, name)


def _subtask_checklist_issues(
    name: str, fields: dict, body: str, artifacts_dir: Path
) -> list:
    """Check a parent's checklist against the subtasks on disk.

    The checklist is generated, so any difference from the rewritten
    body is drift: a missing, stale, duplicated, misticked, or misordered
    entry. Reported as one error naming the offenders. Ticks use
    :func:`_ticked`: terminal states (``complete`` or ``invalid``) are
    expected ticked, live states unticked.
    """
    if fields.get("type") not in PARENT_TYPES:
        return []
    expected = _parent_subtask_entries(artifacts_dir, name)
    if rewrite_subtasks_section(body, expected) == body:
        return []
    actual_pairs = parse_subtasks_section(body)
    expected_map = {
        sub_name: _ticked(state) for sub_name, _, state in expected
    }
    actual_map: dict = {}
    for sub_name, ticked in actual_pairs:
        actual_map.setdefault(sub_name, ticked)
    problems = []
    missing = [sub for sub in expected_map if sub not in actual_map]
    if missing:
        problems.append("missing " + ", ".join(missing))
    stale = [sub for sub in actual_map if sub not in expected_map]
    if stale:
        problems.append("not a subtask here: " + ", ".join(stale))
    misticked = [
        sub
        for sub in expected_map
        if sub in actual_map and actual_map[sub] != expected_map[sub]
    ]
    if misticked:
        problems.append("wrong tick: " + ", ".join(misticked))
    if len(actual_pairs) != len(actual_map):
        problems.append("duplicate entries")
    if not problems:
        problems.append("entries out of order or malformed lines")
    return [
        (
            "error",
            "subtasks-drift",
            f"{name}: '{SUBTASKS_HEADING}' checklist is stale "
            f"({'; '.join(problems)}); run `sync-subtasks` to rewrite it",
        )
    ]


def _closure_issues(name: str, fields: dict, artifacts_dir: Path) -> list:
    """Parent-closure consistency rules as ``(level, rule, message)``.

    Pure: reads the subtask files, never writes; shared by ``validate``
    and the later read-only ``check`` gate. Both rules are errors and
    hold together as "closed means closed, everywhere":

    - ``parent-not-closed``: every subtask is terminal
      (:data:`TERMINAL_STATES`) but the parent itself is not.
    - ``parent-complete-live-subtask``: a ``complete`` parent with a
      live subtask. An ``invalid`` parent is exempt — invalidation can
      deliberately orphan work.
    """
    if fields.get("type") not in PARENT_TYPES:
        return []
    subtasks = _parent_subtask_entries(artifacts_dir, name)
    if not subtasks:
        return []
    state = str(fields.get("state", ""))
    live = [
        sub_name
        for sub_name, _, sub_state in subtasks
        if not _ticked(sub_state)
    ]
    issues = []
    if state == "complete" and live:
        issues.append(
            (
                "error",
                "parent-complete-live-subtask",
                f"{name}: task is complete but has live subtasks: "
                + ", ".join(live),
            )
        )
    if state not in TERMINAL_STATES and not live:
        issues.append(
            (
                "error",
                "parent-not-closed",
                f"{name}: all subtasks are terminal "
                f"but the task is still {state}",
            )
        )
    return issues


def _chain_files(artifacts_dir: Path, path: Path) -> tuple:
    """Files making up a task's chain: the task itself, its ancestors
    (walked upward via ``parent`` links), and the subtasks of each.

    Returns ``(chain, issues)``: ``chain`` is the deduped file list
    sorted by filename; ``issues`` is ``(level, rule, message)``
    triples — one ``chain-broken`` error per broken link in the
    ancestor walk (unparseable file, missing parent file, or a
    parent-link cycle), after which the walk stops. Pure: never
    writes.
    """
    issues = []
    names = {path.name}
    current = path
    while True:
        try:
            fields, _ = read_task(current)
        except TasksError as exc:
            issues.append(("error", "chain-broken", str(exc)))
            break
        parent = fields.get("parent")
        if not isinstance(parent, str) or not parent:
            break
        if parent in names:
            issues.append(
                (
                    "error",
                    "chain-broken",
                    f"{current.name}: parent link cycle at {parent}",
                )
            )
            break
        parent_path = artifacts_dir / parent
        if not parent_path.is_file():
            issues.append(
                (
                    "error",
                    "chain-broken",
                    f"{current.name}: parent file not found: {parent}",
                )
            )
            break
        names.add(parent)
        current = parent_path
    for name in sorted(names):
        for sub_name, _, _ in _parent_subtask_entries(artifacts_dir, name):
            names.add(sub_name)
    chain = [artifacts_dir / name for name in sorted(names)]
    return chain, issues


# --------------------------------------------------------------------- #
# Commands                                                        #
# --------------------------------------------------------------------- #


def cmd_init(args: argparse.Namespace) -> int:
    """Create tasks/tasks.yaml and the artifacts dir; install the CLI
    script and templates next to the config. Idempotent: re-running
    installs missing files and updates any that differ.

    A legacy repo-root ``.tasks.yaml`` is moved into ``tasks/``.
    """
    if args.config:
        config_path = Path(args.config)
        root = config_path.resolve().parent
    else:
        root = args.cwd
        config_path = root / DEFAULT_ARTIFACTS_DIR / CONFIG_NAME
        _migrate_legacy_config(root, config_path)
    if config_path.exists():
        print(f"{config_path} already exists; leaving it unchanged")
        existing = parse_yaml_subset(config_path.read_text(encoding="utf-8"))
        artifacts_value = args.dir or existing.get(
            "artifacts_dir", DEFAULT_ARTIFACTS_DIR
        )
    else:
        artifacts_value = args.dir or DEFAULT_ARTIFACTS_DIR
        lines = [f"artifacts_dir: {_quote(artifacts_value)}"]
        if args.author:
            lines.append(f"author: {_quote(args.author)}")
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"created {config_path}")
    artifacts_dir = Path(artifacts_value)
    if not artifacts_dir.is_absolute():
        artifacts_dir = root / artifacts_dir
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    print(f"artifacts dir ready: {artifacts_dir}")
    install_dir = config_path.resolve().parent
    _install_tooling(install_dir)
    print(f"CLI ready: {install_dir / 'tasks.py'} -h")
    return 0


def _migrate_legacy_config(root: Path, config_path: Path) -> None:
    """Move a repo-root .tasks.yaml into tasks/tasks.yaml (one-time).

    When both files exist the legacy file is left in place untouched —
    deleting user data silently is worse than a leftover file.
    """
    legacy = root / LEGACY_CONFIG_NAME
    if not legacy.is_file():
        return
    if config_path.is_file():
        _warn(
            f"{LEGACY_CONFIG_NAME} still exists but {config_path} takes "
            "precedence; remove the legacy file by hand if it is stale"
        )
        return
    config_path.parent.mkdir(parents=True, exist_ok=True)
    legacy.replace(config_path)
    print(f"moved {legacy} -> {config_path}")


def _install_file(
    source: Path, target: Path, executable: bool = False
) -> None:
    """Copy ``source`` onto ``target`` when missing or different.

    Byte-identical targets are left untouched, so re-running ``init``
    is a cheap no-op. ``target`` may be the running script itself.
    """
    data = source.read_bytes()
    if target.is_file() and target.read_bytes() == data:
        print(f"{target.name}: up to date")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    if executable:
        target.chmod(0o755)
    print(f"installed {target}")


def _install_tooling(install_dir: Path) -> None:
    """Install (or update) the CLI script and templates in ``install_dir``.

    Templates come from the ``_BUNDLED_TEMPLATES`` embedded in this
    script, never from a ``templates/`` dir on disk: when re-running
    from the installed location, the only on-disk templates are the
    (possibly altered) install targets themselves.
    """
    script_source = Path(__file__).resolve()
    script_target = install_dir / "tasks.py"
    if script_target == script_source:
        # Running from the install location: the script is itself by
        # definition; nothing to copy.
        print(f"{script_target.name}: already the running script")
    else:
        _install_file(script_source, script_target, executable=True)
    templates_target = install_dir / "templates"
    for name in sorted(_BUNDLED_TEMPLATES):
        data = _BUNDLED_TEMPLATES[name].encode("utf-8")
        target = templates_target / name
        if target.is_file() and target.read_bytes() == data:
            print(f"{target.name}: up to date")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        print(f"installed {target}")


def cmd_new(args: argparse.Namespace) -> int:
    """Clone a template, fill frontmatter, assign the next number."""
    cfg = _load_config(args)
    artifacts_dir = cfg.artifacts_dir
    author = resolve_author(args.author, cfg.author, args.cwd)
    if args.parent and args.kind != "subtask":
        raise TasksError("--parent is only valid for subtask")
    # Create the artifacts dir up front so parent resolution can scan it.
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    parent_name = None
    if args.parent:
        parent_path = resolve_id(artifacts_dir, args.parent)
        parent_fields, _ = read_task(parent_path)
        if parent_fields.get("type") not in PARENT_TYPES:
            raise TasksError(
                f"parent {parent_path.name} has type "
                f"{parent_fields.get('type')!r}; parents must be task or bug"
            )
        parent_name = parent_path.name
    if args.kind == "subtask" and parent_name is None:
        raise TasksError("subtask requires --parent FILE")
    template, template_name = _load_template(artifacts_dir, args.kind)
    values = {
        "title": args.title,
        "author": author,
        "date": _today(),
        "parent": parent_name or "",
    }
    filled = _PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], template)
    fields, body = parse_task(filled, template_name)
    if parent_name is not None:
        fields["parent"] = parent_name
    fields["state"] = args.state or "open"
    if args.priority:
        fields["priority"] = args.priority
    if args.tags is not None:
        fields["tags"] = [
            item.strip() for item in args.tags.split(",") if item.strip()
        ]
    if args.reason:
        fields["reason"] = args.reason
    _warn_if_invalid_without_reason(fields)
    if args.slug:
        slug = args.slug
        if re.fullmatch(r"[A-Za-z0-9\-_]+", slug) is None:
            raise TasksError(
                f"invalid slug {slug!r}: allowed characters are "
                "[a-zA-Z0-9-_]"
            )
        if len(slug) > MAX_SLUG_LENGTH:
            raise TasksError(
                f"slug is {len(slug)} characters; the maximum is "
                f"{MAX_SLUG_LENGTH}. The task number is the durable "
                "identifier — pick a shorter slug."
            )
    else:
        slug = slugify(args.title)
        if not slug:
            raise TasksError(
                "could not derive a slug from the title; pass --slug SLUG"
            )
    # Best-effort concurrency: re-scan right before write, fail on collision.
    number = next_number(artifacts_dir)
    path = artifacts_dir / f"{number:03d}_{slug}.md"
    if path.exists():
        raise TasksError(f"filename collision: {path.name} already exists")
    path.write_text(render_task(fields, body), encoding="utf-8")
    if parent_name is not None:
        _sync_parent_subtasks(artifacts_dir, parent_name)
    print(path)
    return 0


def _split_multi(flag: str, values: Optional[list]) -> Optional[set]:
    """Flatten repeatable, comma-delimited filter values.

    ``--state draft,open --state invalid`` yields ``{draft, open,
    invalid}``. Returns ``None`` when the flag was not given at all, so
    an absent filter differs from a filter that matches nothing.
    """
    if values is None:
        return None
    wanted = set()
    for value in values:
        for part in value.split(","):
            item = part.strip()
            if item:
                wanted.add(item)
    if not wanted:
        raise TasksError(f"{flag} needs at least one non-empty value")
    return wanted


def _format_row(number: int, fields: dict, depth: int = 0) -> str:
    """One listing line, indented two spaces per nesting depth."""
    return (
        f"{'  ' * depth}{number:03d}  {fields.get('state', '')}  "
        f"{fields.get('type', '')}  {fields.get('title', '')}"
    )


def _print_tree(rows: list) -> None:
    """Print rows with subtasks indented under their parent.

    Nesting is one level deep because subtasks cannot have subtasks. A
    subtask whose parent is not part of the listing — filtered out, or a
    parent that is itself a subtask — is printed at the top level rather
    than hidden.
    """
    parent_names = {
        name for _, fields, name in rows if fields.get("type") in PARENT_TYPES
    }
    children: dict = {}
    roots = []
    for row in rows:
        name = row[2]
        parent = row[1].get("parent")
        if (
            row[1].get("type") == "subtask"
            and isinstance(parent, str)
            and parent in parent_names
            and parent != name
        ):
            children.setdefault(parent, []).append(row)
        else:
            roots.append(row)
    for root in roots:
        print(_format_row(root[0], root[1]))
        for child in children.get(root[2], []):
            print(_format_row(child[0], child[1], depth=1))


def cmd_list(args: argparse.Namespace) -> int:
    """One line per task: `ID  state  type  title`.

    Filters accept comma-delimited values and may be repeated: values
    within one flag are OR-ed, different flags are AND-ed. With
    ``--tree`` subtasks are indented under their parent task.

    Unparseable files are skipped with a stderr warning so one corrupt
    file cannot take down the survey of the whole corpus.
    """
    artifacts_dir = _require_artifacts_dir(_load_config(args))
    state_filter = _split_multi("--state", args.state)
    type_filter = _split_multi("--type", args.type)
    author_filter = _split_multi("--author", args.author)
    tag_filter = _split_multi("--tag", args.tag)
    rows = []
    for path in sorted(artifacts_dir.iterdir()):
        match = _TASK_FILE_RE.match(path.name)
        if match is None:
            continue
        try:
            fields, _ = read_task(path)
        except TasksError as exc:
            _warn(f"skipping {path.name}: {exc}")
            continue
        rows.append((int(match.group(1)), fields, path.name))
    if state_filter is not None:
        rows = [row for row in rows if row[1].get("state") in state_filter]
    if type_filter is not None:
        rows = [row for row in rows if row[1].get("type") in type_filter]
    if author_filter is not None:
        rows = [row for row in rows if row[1].get("author") in author_filter]
    if tag_filter is not None:
        rows = [
            row for row in rows if tag_filter & set(row[1].get("tags") or [])
        ]
    if args.tree:
        _print_tree(rows)
        return 0
    for number, fields, _ in rows:
        print(_format_row(number, fields))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    """Print the task file verbatim."""
    cfg = _load_config(args)
    path = resolve_id(cfg.artifacts_dir, args.id)
    sys.stdout.write(path.read_text(encoding="utf-8"))
    return 0


def cmd_next_id(args: argparse.Namespace) -> int:
    """Print the next task number, e.g. `017`."""
    artifacts_dir = _require_artifacts_dir(_load_config(args))
    print(f"{next_number(artifacts_dir):03d}")
    return 0


def _parent_close_hint(artifacts_dir: Path, parent_name: str) -> Optional[str]:
    """Note line for a parent whose subtasks are all terminal while
    the parent itself is still live; ``None`` otherwise.

    Pure: reads the corpus, never writes. :func:`_apply_state` fires
    the note only on the transition into this state.
    """
    parent_path = artifacts_dir / parent_name
    if not parent_path.is_file():
        return None
    try:
        parent_fields, _ = read_task(parent_path)
    except TasksError:
        return None
    if str(parent_fields.get("state", "")) in TERMINAL_STATES:
        return None
    subtasks = _parent_subtask_entries(artifacts_dir, parent_name)
    if not subtasks or not all(_ticked(state) for _, _, state in subtasks):
        return None
    return (
        f"note: parent {parent_name} is now fully closed \u2014 "
        f"close it with: tasks.py set-state {parent_name} complete"
    )


def _apply_state(
    artifacts_dir: Path, path: Path, state: str, reason: Optional[str]
) -> list:
    """Set ``path``'s state; returns hint lines (stderr material).

    Writes the new state (and ``reason`` when given), refreshes
    ``updated``, warns on invalid-without-reason, and resyncs the
    parent's checklist. When a terminal ``state`` closes the last
    live subtask of a live parent, the returned note names the one
    command that closes the parent; it fires only on that
    transition, never when the parent was already all-terminal or is
    itself terminal. Parents are depth 1 in the data model (only
    subtasks have a ``parent``), so no recursive walk is needed.
    """
    fields, body = read_task(path)
    parent = fields.get("parent")
    parent_name = parent if isinstance(parent, str) else ""
    already_hinted = False
    if state in TERMINAL_STATES and parent_name:
        already_hinted = (
            _parent_close_hint(artifacts_dir, parent_name) is not None
        )
    fields["state"] = state
    if reason is not None:
        fields["reason"] = reason
    fields["updated"] = _today()
    _warn_if_invalid_without_reason(fields)
    path.write_text(render_task(fields, body), encoding="utf-8")
    _sync_parents(artifacts_dir, [parent_name])
    if state not in TERMINAL_STATES or not parent_name or already_hinted:
        return []
    hint = _parent_close_hint(artifacts_dir, parent_name)
    return [hint] if hint is not None else []


def cmd_set_state(args: argparse.Namespace) -> int:
    """Change a task's state (any→any, no workflow enforcement); the
    ``reason`` field is set when given; ``updated`` is refreshed.
    The path prints on stdout; hints go to stderr."""
    artifacts_dir = _require_artifacts_dir(_load_config(args))
    path = resolve_id(artifacts_dir, args.id)
    hints = _apply_state(artifacts_dir, path, args.state, args.reason)
    print(path)
    for hint in hints:
        print(hint, file=sys.stderr)
    return 0


def cmd_close(args: argparse.Namespace) -> int:
    """Close a task in one step: a terminal state (default
    ``complete``) applied via :func:`_apply_state`.

    Unlike ``set-state`` (permissive any→any), ``close`` enforces the
    closure invariant at write time: a parent with live subtasks is
    refused, naming them. ``--state invalid`` without ``--reason``
    warns rather than refusing, as ``set-state`` does; ``--reason``
    with any state is recorded, also matching ``set-state``.
    """
    artifacts_dir = _require_artifacts_dir(_load_config(args))
    path = resolve_id(artifacts_dir, args.id)
    fields, _ = read_task(path)
    if fields.get("type") in PARENT_TYPES:
        live = [
            name
            for name, _, sub_state in _parent_subtask_entries(
                artifacts_dir, path.name
            )
            if not _ticked(sub_state)
        ]
        if live:
            raise TasksError(
                f"{path.name} has live subtasks: " + ", ".join(live)
            )
    hints = _apply_state(artifacts_dir, path, args.state, args.reason)
    print(path)
    for hint in hints:
        print(hint, file=sys.stderr)
    return 0


def cmd_set(args: argparse.Namespace) -> int:
    """Generic validated frontmatter edit; every field except ``created``
    is settable, each with per-field validation.
    ``updated`` is refreshed unless it is the field being set."""
    artifacts_dir = _require_artifacts_dir(_load_config(args))
    path = resolve_id(artifacts_dir, args.id)
    field, value = args.field, args.value
    if field == "created":
        raise TasksError(
            "'created' cannot be set; it is fixed at creation time"
        )
    if field not in CANONICAL_ORDER:
        settable = ", ".join(
            name for name in CANONICAL_ORDER if name != "created"
        )
        raise TasksError(f"unknown field {field!r}; settable: {settable}")
    fields, body = read_task(path)
    old_parent = fields.get("parent")
    if field == "tags":
        fields["tags"] = [
            item.strip() for item in value.split(",") if item.strip()
        ]
    elif field == "parent":
        if fields.get("type") != "subtask":
            raise TasksError(
                "'parent' is only allowed on subtasks; use "
                "`new subtask --parent` to create one"
            )
        parent_path = resolve_id(artifacts_dir, value)
        _validate_parent_file(artifacts_dir, parent_path.name)
        fields["parent"] = parent_path.name
    elif field == "type":
        if value not in TYPES:
            raise TasksError(f"type must be one of: {', '.join(TYPES)}")
        if value != "subtask" and fields.get("parent"):
            raise TasksError(
                f"cannot set type to {value!r}: 'parent' is set and "
                "parent is forbidden on non-subtasks"
            )
        fields["type"] = value
        if value == "subtask":
            parent_name = fields.get("parent")
            if not parent_name:
                raise TasksError(
                    "subtask requires a parent; create it with "
                    "`new subtask --parent` instead"
                )
            _validate_parent_file(artifacts_dir, parent_name)
    elif field == "updated":
        _validate_date("updated", value)
        fields["updated"] = value
    elif field in ("title", "author", "reason"):
        if not value.strip():
            raise TasksError(f"{field} must be non-empty")
        fields[field] = value
    else:  # state / priority, validated against their enums
        valid = _FIELD_ENUMS[field]
        if value not in valid:
            raise TasksError(f"{field} must be one of: {', '.join(valid)}")
        fields[field] = value
    if field != "updated":
        fields["updated"] = _today()
    _warn_if_invalid_without_reason(fields)
    path.write_text(render_task(fields, body), encoding="utf-8")
    _sync_parents(artifacts_dir, [old_parent, fields.get("parent")])
    print(path)
    return 0


def _validate_file(path: Path, artifacts_dir: Path) -> list:
    """Check one file against the schema; returns ``[(level, rule,
    message)]`` where level is ``"error"`` or ``"warning"`` and rule is a
    stable id (``schema``, ``unexpected-file``, ``subtasks-drift``, or a
    closure rule). Never raises for file content problems; parse failures
    become errors."""
    name = path.name
    issues = []
    if _TASK_FILE_RE.match(name) is None:
        issues.append(
            (
                "error",
                "unexpected-file",
                f"{name}: filename does not match NNN_slug.md",
            )
        )
        return issues
    try:
        fields, body = read_task(path)
    except TasksError as exc:
        issues.append(("error", "schema", f"{name}: {exc}"))
        return issues
    issues.extend(_field_issues(name, fields, artifacts_dir))
    issues.extend(_subtask_checklist_issues(name, fields, body, artifacts_dir))
    issues.extend(_closure_issues(name, fields, artifacts_dir))
    for token, targets in scan_links(body):
        for target in targets:
            if not (artifacts_dir / target).is_file():
                issues.append(
                    ("error", "schema", f"{name}: dangling {token}: {target}")
                )
    return issues


def _field_issues(name: str, fields: dict, artifacts_dir: Path) -> list:
    """Schema checks for one parsed frontmatter."""
    issues = []

    def err(message: str) -> None:
        issues.append(("error", "schema", f"{name}: {message}"))

    def warn(message: str) -> None:
        issues.append(("warning", "schema", f"{name}: {message}"))

    for field in ("title", "type", "state", "author", "created", "updated"):
        if field not in fields:
            err(f"missing required field '{field}'")
    for field in ("title", "author"):
        if field in fields and (
            not isinstance(fields[field], str) or not fields[field].strip()
        ):
            err(f"{field} must be a non-empty string")
    for field, valid in _FIELD_ENUMS.items():
        value = fields.get(field)
        if field in fields and (
            not isinstance(value, str) or value not in valid
        ):
            err(f"{field} {value!r} is not one of: {', '.join(valid)}")
    for field in ("created", "updated"):
        if field in fields and not _is_date(fields[field]):
            err(f"{field} must be a date in YYYY-MM-DD form")

    type_value = fields.get("type")
    parent = fields.get("parent")
    if type_value == "subtask":
        if not isinstance(parent, str) or not parent:
            err("subtask is missing required field 'parent'")
        else:
            parent_path = artifacts_dir / parent
            if not parent_path.is_file():
                err(f"parent file not found: {parent}")
            else:
                try:
                    parent_fields, _ = read_task(parent_path)
                except TasksError as exc:
                    err(f"parent {parent}: {exc}")
                else:
                    if parent_fields.get("type") not in PARENT_TYPES:
                        err(
                            f"parent {parent} has type "
                            f"{parent_fields.get('type')!r}; parents must "
                            "be task or bug"
                        )
    elif parent:
        err(
            f"'parent' is forbidden on non-subtask "
            f"(type is {type_value!r})"
        )

    if fields.get("state") == "invalid" and not fields.get("reason"):
        warn(WARNING_INVALID_NO_REASON)
    reason = fields.get("reason")
    if reason is not None and (
        not isinstance(reason, str) or not reason.strip()
    ):
        err("reason must be a non-empty string")
    tags = fields.get("tags")
    if tags is not None:
        if not isinstance(tags, list):
            err("tags must be an inline list, e.g. [cli, auth]")
        elif any(not isinstance(item, str) or not item for item in tags):
            err("tags items must be non-empty strings")
    for key in sorted(k for k in fields if k not in CANONICAL_ORDER):
        warn(f"unknown frontmatter key '{key}'")
    return issues


def cmd_validate(args: argparse.Namespace) -> int:
    """Run every schema check on the given tasks (or all of them).

    Errors exit 2; warnings-only still exits 0, with all issues listed on
    stdout as ``error: <file>: ...`` / ``warning: <file>: ...`` lines.
    Any file in the artifacts dir not matching ``NNN_slug.md`` is an
    error, except the installed tooling (``tasks.py``, ``tasks.yaml``,
    and the ``templates/`` dir), which is ignored. A parent's
    ``## Subtasks`` checklist must match its subtasks; drift is an error
    that ``sync-subtasks`` repairs. Parent closure is enforced too: all
    subtasks terminal while the parent is not, or a complete parent with
    live subtasks, are errors.

    With ``--json`` the issues print as a JSON array of
    ``{"level", "file", "rule", "message", "fix"}`` objects instead
    (see :func:`_json_record`) — a stable, machine-readable schema.
    Exit codes are identical to text mode; a clean run prints ``[]``.
    """
    cfg = _load_config(args)
    if args.id:
        paths = [resolve_id(cfg.artifacts_dir, arg) for arg in args.id]
        artifacts_dir = cfg.artifacts_dir
    else:
        artifacts_dir = _require_artifacts_dir(cfg)
        paths = sorted(
            p
            for p in artifacts_dir.iterdir()
            if p.is_file() and p.name not in NON_TASK_ENTRIES
        )
    issues = []  # (filename, level, rule, message)
    for path in paths:
        for level, rule, message in _validate_file(path, artifacts_dir):
            issues.append((path.name, level, rule, message))
    if args.json:
        records = [
            _json_record(level, rule, name, message)
            for name, level, rule, message in issues
        ]
        print(json.dumps(records, indent=2))
    else:
        for _name, level, _rule, message in issues:
            print(f"{level}: {message}")
    return 2 if any(level == "error" for _, level, _, _ in issues) else 0


def _bare_message(filename: str, message: str) -> str:
    """Strip the ``"<file>: "`` prefix issue messages embed.

    Check helpers build messages with the filename baked in for the
    text line format; the JSON schema carries ``file`` and the bare
    ``message`` as separate fields. The already-known filename is
    passed in, so the message is never re-split to find it.
    """
    prefix = f"{filename}: "
    if message.startswith(prefix):
        message = message[len(prefix) :]
    return message


def _json_record(
    level: str,
    rule: str,
    filename: str,
    message: str,
    fix: Optional[str] = None,
) -> dict:
    """Build one JSON violation record — a stable, machine-readable API.

    The keys are exactly ``level``, ``file``, ``rule``, ``message``,
    and ``fix``; ``fix`` is null when the rule has no single repair
    command (``chain-broken``) and always for ``validate``. The key
    set and the rule ids are stable: consumers may rely on them.
    """
    return {
        "level": level,
        "file": filename,
        "rule": rule,
        "message": _bare_message(filename, message),
        "fix": fix,
    }


def _check_line(filename: str, message: str, fix: Optional[str]) -> str:
    """Format one ``check`` violation line.

    ``message`` is a check helper's triple message, which embeds the
    filename as a ``"<file>: "`` prefix (see :func:`_bare_message`);
    the line names the file itself. ``fix`` is the concrete repair
    command, or ``None`` (``chain-broken``: no single command repairs
    a hand-broken ``parent`` link).
    """
    line = f"error: {filename}: {_bare_message(filename, message)}"
    if fix is not None:
        line += f" \u2014 fix: {fix}"
    return line


def cmd_check(args: argparse.Namespace) -> int:
    """Read-only chain gate for scripts and CI.

    The chain is the target task, its ancestors (via ``parent``
    links), and every subtask of each. Chain files are checked for
    ``## Subtasks`` checklist drift and parent-closure consistency; a
    broken ancestor walk (missing or unparseable parent, link cycle)
    is itself a violation. With ``--closed`` the target's state must
    be terminal (:data:`TERMINAL_STATES`).

    Never writes: drift is reported, not repaired — every violation
    is one ``error: <filename>: <description> \u2014 fix: <command>``
    line, sorted by filename then rule. Exit codes: 0 clean,
    2 violations, 1 usage error or unresolvable id.

    With ``--json`` violations print as a JSON array of
    ``{"level", "file", "rule", "message", "fix"}`` objects instead
    (see :func:`_json_record`) — a stable, machine-readable schema.
    Exit codes are identical to text mode; a clean chain prints
    ``[]``.
    """
    cfg = _load_config(args)
    path = resolve_id(cfg.artifacts_dir, args.id)
    artifacts_dir = cfg.artifacts_dir
    chain, issues = _chain_files(artifacts_dir, path)
    violations = []  # (filename, rule, level, message, fix)
    for level, rule, message in issues:
        filename = message.split(": ", 1)[0]
        violations.append((filename, rule, level, message, None))
    fixes = {
        "subtasks-drift": "tasks.py sync-subtasks {name}",
        "parent-not-closed": "tasks.py set-state {name} complete",
        "parent-complete-live-subtask": (
            "tasks.py set-state {name} in-progress"
        ),
    }
    for chain_path in chain:
        name = chain_path.name
        try:
            fields, body = read_task(chain_path)
        except TasksError:
            continue  # unparseable walk member, already chain-broken
        checks = _subtask_checklist_issues(name, fields, body, artifacts_dir)
        checks += _closure_issues(name, fields, artifacts_dir)
        for level, rule, message in checks:
            fix = fixes[rule].format(name=name)
            violations.append((name, rule, level, message, fix))
    if args.closed:
        try:
            target_fields, _ = read_task(path)
        except TasksError:
            target_fields = None  # already reported as chain-broken
        if target_fields is not None:
            state = str(target_fields.get("state", ""))
            if state not in TERMINAL_STATES:
                message = (
                    f"{path.name}: state {state!r} is not terminal; "
                    f"--closed requires one of: "
                    f"{', '.join(TERMINAL_STATES)}"
                )
                fix = f"tasks.py set-state {path.name} complete"
                violations.append(
                    (path.name, "target-not-terminal", "error", message, fix)
                )
    ordered = sorted(violations, key=lambda v: (v[0], v[1], v[3], v[4] or ""))
    if args.json:
        records = [
            _json_record(level, rule, filename, message, fix)
            for filename, rule, level, message, fix in ordered
        ]
        print(json.dumps(records, indent=2))
    else:
        for filename, _rule, _level, message, fix in ordered:
            print(_check_line(filename, message, fix))
    return 2 if violations else 0


def cmd_sync_subtasks(args: argparse.Namespace) -> int:
    """Rewrite parents' ``## Subtasks`` checklists from the task files.

    With no arguments every task/bug is resynced; otherwise only the
    given ids. The checklist is generated, so this is the repair path
    for drift that ``validate`` reports (hand edits, files added or
    edited outside the CLI, or tasks filed before checklists existed).
    """
    artifacts_dir = _require_artifacts_dir(_load_config(args))
    if args.id:
        paths = [resolve_id(artifacts_dir, arg) for arg in args.id]
    else:
        paths = sorted(
            p
            for p in artifacts_dir.iterdir()
            if _TASK_FILE_RE.match(p.name) is not None
        )
    for path in paths:
        fields, _ = read_task(path)
        if fields.get("type") not in PARENT_TYPES:
            if not args.id:
                # A full sweep covers every task/bug; subtasks have no
                # checklist of their own.
                continue
            raise TasksError(
                f"{path.name} has type {fields.get('type')!r}; "
                "subtasks hang off task or bug"
            )
        changed = _sync_parent_subtasks(artifacts_dir, path.name)
        print(changed or f"{path.name}: up to date")
    return 0


def cmd_links(args: argparse.Namespace) -> int:
    """Print outbound and inbound link relationships for a task.
    Dangling targets are flagged but do not change the exit code."""
    artifacts_dir = _require_artifacts_dir(_load_config(args))
    path = resolve_id(artifacts_dir, args.id)
    _, body = read_task(path)
    name = path.name
    print(name)
    print("outbound:")
    outbound = scan_links(body)
    if not outbound:
        print("  (none)")
    for token, targets in outbound:
        for target in targets:
            if (artifacts_dir / target).is_file():
                dangling = ""
            else:
                dangling = " (dangling)"
            print(f"  {token}: {target}{dangling}")
    print("inbound:")
    inbound = []
    for other in sorted(artifacts_dir.iterdir()):
        if other.name == name or _TASK_FILE_RE.match(other.name) is None:
            continue
        try:
            _, other_body = read_task(other)
        except TasksError:
            continue
        for token, targets in scan_links(other_body):
            if name in targets:
                inbound.append((other.name, token))
    if not inbound:
        print("  (none)")
    for source, token in inbound:
        print(f"  {source} ({token})")
    return 0


def cmd_grep(args: argparse.Namespace) -> int:
    """Pass-through: ``rg <args> <artifacts_dir>``; exit code propagated.

    The installed tooling (tasks.py, tasks.yaml, templates/) is excluded
    so hits are always task content.
    """
    artifacts_dir = _require_artifacts_dir(_load_config(args))
    excludes = [
        "--glob",
        "!tasks.py",
        "--glob",
        "!tasks.yaml",
        "--glob",
        "!templates",
    ]
    try:
        proc = subprocess.run(
            ["rg", *excludes, *args.rg_args, str(artifacts_dir)], check=False
        )
    except FileNotFoundError:
        raise TasksError(
            "rg (ripgrep) not found in PATH; install it to use grep"
        ) from None
    return proc.returncode


class _Parser(argparse.ArgumentParser):
    """ArgumentParser that exits 1 (not 2) on usage errors."""

    def error(self, message: str) -> NoReturn:
        self.exit(1, f"{self.prog}: error: {message}\n")


def _add_global(
    parser: argparse.ArgumentParser, suppress_default: bool = False
) -> None:
    """Add the global ``--config``/``--dir`` flags to ``parser``.

    Subparsers must pass ``suppress_default=True``: argparse applies a
    subparser's defaults to the shared namespace even when the flag is
    absent, which would clobber a value given before the subcommand.
    With SUPPRESS the subparser sets nothing unless the flag is given
    after the subcommand, so ``tasks.py --dir X list`` and
    ``tasks.py list --dir X`` behave the same.
    """
    default = argparse.SUPPRESS if suppress_default else None
    parser.add_argument(
        "--config",
        metavar="PATH",
        default=default,
        help=(
            "path to the config file (default: walk upward from cwd for "
            f"{DEFAULT_ARTIFACTS_DIR}/{CONFIG_NAME})"
        ),
    )
    parser.add_argument(
        "--dir",
        metavar="PATH",
        default=default,
        help="override the configured artifacts dir",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="tasks.py",
        description="Zero-dependency markdown task tracker.",
    )
    _add_global(parser)
    sub = parser.add_subparsers(dest="command", metavar="command")

    p = sub.add_parser(
        "init",
        help=(
            "create the config, artifacts dir, and install the CLI + "
            "templates into tasks/"
        ),
    )
    _add_global(p, suppress_default=True)
    p.add_argument("--author", metavar="NAME")
    p.set_defaults(command="init", func=cmd_init)

    p = sub.add_parser("new", help="create a task/bug/subtask from a template")
    _add_global(p, suppress_default=True)
    p.add_argument("kind", choices=["task", "bug", "subtask"])
    p.add_argument("title")
    p.add_argument("--parent", metavar="FILE")
    p.add_argument("--author", metavar="NAME")
    p.add_argument("--priority", choices=["low", "medium", "high"])
    p.add_argument("--tags", metavar="A,B")
    p.add_argument("--slug", metavar="SLUG")
    p.add_argument(
        "--state",
        choices=["draft", "open", "in-progress", "complete", "invalid"],
    )
    p.add_argument("--reason")
    p.set_defaults(command="new", func=cmd_new)

    p = sub.add_parser("list", help="list tasks, one per line")
    _add_global(p, suppress_default=True)
    p.add_argument(
        "--state",
        action="append",
        metavar="STATE[,STATE...]",
        help="match any of these states (comma-separated, repeatable)",
    )
    p.add_argument(
        "--type",
        action="append",
        metavar="TYPE[,TYPE...]",
        help="match any of these types (comma-separated, repeatable)",
    )
    p.add_argument(
        "--tag",
        action="append",
        metavar="TAG[,TAG...]",
        help="match any of these tags (comma-separated, repeatable)",
    )
    p.add_argument(
        "--author",
        action="append",
        metavar="AUTHOR[,AUTHOR...]",
        help="match any of these authors (comma-separated, repeatable)",
    )
    p.add_argument(
        "--tree",
        action="store_true",
        help="indent subtasks under their parent task",
    )
    p.set_defaults(command="list", func=cmd_list)

    p = sub.add_parser("show", help="print a task file verbatim")
    _add_global(p, suppress_default=True)
    p.add_argument("id")
    p.set_defaults(command="show", func=cmd_show)

    p = sub.add_parser("set-state", help="change a task's state")
    _add_global(p, suppress_default=True)
    p.add_argument("id")
    p.add_argument("state", choices=STATES)
    p.add_argument("--reason")
    p.set_defaults(command="set-state", func=cmd_set_state)

    p = sub.add_parser(
        "close",
        help="close a task in one step (default state: complete)",
        description=(
            "Set a terminal state in one step. A parent with live "
            "subtasks is refused, naming them (set-state stays "
            "permissive); otherwise behaves like set-state, "
            "including the invalid-without-reason warning."
        ),
    )
    _add_global(p, suppress_default=True)
    p.add_argument("id")
    p.add_argument(
        "--state",
        choices=TERMINAL_STATES,
        default="complete",
        help="terminal state to apply (default: complete)",
    )
    p.add_argument("--reason")
    p.set_defaults(command="close", func=cmd_close)

    p = sub.add_parser("set", help="edit a frontmatter field")
    _add_global(p, suppress_default=True)
    p.add_argument("id")
    p.add_argument("field")
    p.add_argument("value")
    p.set_defaults(command="set", func=cmd_set)

    p = sub.add_parser(
        "validate",
        help="check tasks against the schema",
        epilog=(
            "--json prints violations as a JSON array of {level, file, "
            "rule, message, fix} objects — a stable machine-readable "
            "schema (fix is null); exit codes match text mode"
        ),
    )
    _add_global(p, suppress_default=True)
    p.add_argument("id", nargs="*")
    p.add_argument(
        "--json",
        action="store_true",
        help="emit violations as JSON (stable schema; see epilog)",
    )
    p.set_defaults(command="validate", func=cmd_validate)

    p = sub.add_parser(
        "check",
        help="read-only chain gate for scripts and CI",
        description=(
            "Check a task's chain (the task, its ancestors via parent "
            "links, and their subtasks) for checklist drift and "
            "closure violations. Read-only: reports violations with "
            "the command that fixes each, never writes."
        ),
        epilog=(
            "exit codes: 0 chain is clean; 2 violations found; "
            "1 usage error or unresolvable id. --json prints violations "
            "as a JSON array of {level, file, rule, message, fix} "
            "objects — a stable machine-readable schema"
        ),
    )
    _add_global(p, suppress_default=True)
    p.add_argument("id")
    p.add_argument(
        "--closed",
        action="store_true",
        help="also require the target's state to be terminal",
    )
    p.add_argument(
        "--json",
        action="store_true",
        help="emit violations as JSON (stable schema; see epilog)",
    )
    p.set_defaults(command="check", func=cmd_check)

    p = sub.add_parser(
        "sync-subtasks",
        help="rewrite parents' ## Subtasks checklists from the task files",
    )
    _add_global(p, suppress_default=True)
    p.add_argument(
        "id",
        nargs="*",
        metavar="ID",
        help="task/bug ids to resync (default: every task and bug)",
    )
    p.set_defaults(command="sync-subtasks", func=cmd_sync_subtasks)

    p = sub.add_parser("links", help="show outbound/inbound links")
    _add_global(p, suppress_default=True)
    p.add_argument("id")
    p.set_defaults(command="links", func=cmd_links)

    # `grep` takes no parsed flags: everything after the subcommand is
    # passed to rg verbatim (see _split_grep_argv).
    p = sub.add_parser(
        "grep", help="pass-through to rg over the artifacts dir"
    )
    p.set_defaults(command="grep", func=cmd_grep)

    p = sub.add_parser("next-id", help="print the next task number")
    _add_global(p, suppress_default=True)
    p.set_defaults(command="next-id", func=cmd_next_id)
    return parser


def _split_grep_argv(argv: list) -> tuple:
    """Split argv into (parseable prefix, grep tail).

    Everything after the ``grep`` subcommand is passed to rg verbatim,
    including tokens that look like options, so argparse never sees them.
    Global flags and their values before the subcommand stay parseable.
    """
    prefix = []
    i = 0
    while i < len(argv):
        token = argv[i]
        prefix.append(token)
        if token == "grep":
            return prefix, argv[i + 1 :]
        if token in ("--config", "--dir") and i + 1 < len(argv):
            prefix.append(argv[i + 1])
            i += 2
            continue
        i += 1
    return prefix, []


def main(
    argv: Optional[list] = None,
    cwd: Optional[Union[str, Path]] = None,
) -> int:
    root = Path(cwd) if cwd is not None else Path.cwd()
    root = root.resolve()
    raw = [str(a) for a in argv] if argv is not None else sys.argv[1:]
    parse_argv, grep_tail = _split_grep_argv(raw)
    if grep_tail == ["-h"]:
        # Standard CLI help, not rg's own -h.
        parse_argv.append("-h")
        grep_tail = []
    parser = build_parser()
    args = parser.parse_args(parse_argv)
    if not hasattr(args, "func"):
        parser.print_usage(sys.stderr)
        return 1
    args.cwd = root
    if args.command == "grep":
        args.rg_args = grep_tail
    try:
        return int(args.func(args) or 0)
    except TasksError as exc:
        print(f"tasks.py: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
