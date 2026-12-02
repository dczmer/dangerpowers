---
title: "trigger-testing-skills: install and use the project-local harness copy"
type: subtask
state: open
author: "pi worker"
created: 2026-12-01
updated: 2026-12-01
parent: "001_testing-skills-maintain-a-proj.md"
---

# trigger-testing-skills: install and use the project-local harness copy

## Description

Update `skills/trigger-testing-skills/SKILL.md` so the skill installs and uses
`<source-root>/skills-workspace/test-harness/` instead of assuming a repo-root
`tools/test-harness/` checkout.

- Overview (lines 15–19): replace "the shared harness scripts at the repo-root
  `tools/test-harness/` directory" and "invoke them by absolute path" with the
  installed copy at `<source-root>/skills-workspace/test-harness/`, resolved once
  after install. The consumption rule (exit codes + JSON only) stays as-is.
- Workflow step 2 (Preflight, no spend): insert the install/upgrade step before
  `evaluator.py check` — run the skill's own
  `scripts/install-harness.sh` (added here, forwarding to the canonical harness
  installer the parent task adds) from the project root, then use the installed
  `evaluator.py`/`workspace-manager.sh` by absolute path for the whole campaign.
  An unsatisfiable install (no canonical harness reachable) aborts with the
  installer's exact message, before any spend.
- Step 2a already resolves `python3`; keep that, and drop any dependence on a
  uv project (the harness is stdlib-only).
- Add `skills/trigger-testing-skills/scripts/install-harness.sh` that resolves
  the canonical harness relative to the skill dir
  (`<skill-dir>/../../tools/test-harness`) and calls its installer against the
  project root. `scripts/` currently holds only a stale `__pycache__`.
- Checklist/report text: add the install step to the preflight item so a
  reviewer sees it was run.

Follow `skills/writing-skills/SKILL.md` conventions for the edits.

## Definition of Done

- [ ] `scripts/install-harness.sh` in the skill dir installs
      `skills-workspace/test-harness/` in a scratch project root and exits 0.
- [ ] `SKILL.md` names only the installed harness path; no `tools/test-harness`
      reference remains in it.
- [ ] A scratch project with the skill but no `tools/` at repo root passes the
      skill's documented preflight (`evaluator.py check --harness pi`) under
      `python3`.
- [ ] The skill's checklist includes the install step.

## Links
RELATED TO: 003_shape-testing-skills-install-a.md, 004_retrieval-testing-skills-insta.md, 005_pressure-testing-skills-instal.md
