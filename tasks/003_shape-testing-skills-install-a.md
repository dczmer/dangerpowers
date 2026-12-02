---
title: "shape-testing-skills: install and use the project-local harness copy"
type: subtask
state: open
author: "pi worker"
created: 2026-12-01
updated: 2026-12-01
parent: "001_testing-skills-maintain-a-proj.md"
---

# shape-testing-skills: install and use the project-local harness copy

## Description

Update `skills/shape-testing-skills/SKILL.md` so the skill installs and uses
`<source-root>/skills-workspace/test-harness/` instead of a repo-root
`tools/test-harness/` checkout, and drops the uv-project assumption.

- Overview (line 39): restate the "Staging, capture, validation, and manifest
  recording live in `tools/test-harness/`" paragraph to point at the installed
  copy at `<source-root>/skills-workspace/test-harness/`.
- Workflow preflight (before step 6): add the install/upgrade step, running the
  skill's `scripts/install-harness.sh` (added here) from the project root, then
  invoking the installed scripts by absolute path.
- `skill-body.txt` pipeline (line 270): the snippet currently does
  `sys.path.insert(0, 'tools/test-harness')` from the repo root and `uv run`.
  Re-point it at the installed copy and `python3`, keeping the documented
  `extract_frontmatter` import. Same fix for the campaign-close
  `inventory-update` command (line 345, `uv run python
  tools/test-harness/evaluator.py ...`).
- Add `skills/shape-testing-skills/scripts/install-harness.sh` resolving the
  canonical harness at `<skill-dir>/../../tools/test-harness` and calling its
  installer against the project root.
- Checklist: add the install step so a reviewer sees it ran pre-spend.

Follow `skills/writing-skills/SKILL.md` conventions for the edits.

## Definition of Done

- [ ] `scripts/install-harness.sh` in the skill dir installs
      `skills-workspace/test-harness/` in a scratch project root and exits 0.
- [ ] `SKILL.md` names only the installed harness path; no `tools/test-harness`
      or `uv run` harness invocation remains.
- [ ] The documented `skill-body.txt` snippet runs unmodified under `python3`
      in that scratch project and produces the frontmatter-stripped body.
- [ ] The skill's checklist includes the install step.

## Links
RELATED TO: 002_trigger-testing-skills-install.md, 004_retrieval-testing-skills-insta.md, 005_pressure-testing-skills-instal.md
