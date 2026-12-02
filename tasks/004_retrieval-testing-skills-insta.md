---
title: "retrieval-testing-skills: install and use the project-local harness copy"
type: subtask
state: open
author: "pi worker"
created: 2026-12-01
updated: 2026-12-01
parent: "001_testing-skills-maintain-a-proj.md"
---

# retrieval-testing-skills: install and use the project-local harness copy

## Description

Update `skills/retrieval-testing-skills/SKILL.md` so the skill installs and uses
`<source-root>/skills-workspace/test-harness/` instead of a repo-root
`tools/test-harness/` checkout.

- Overview (line 22): re-point "live in `tools/test-harness/` … invoked from this
  skill's resolved directory" at the installed copy at
  `<source-root>/skills-workspace/test-harness/`.
- Workflow steps 1–2 (preflight, lines 155–164): add the install/upgrade step
  before `evaluator.py check`, running the skill's `scripts/install-harness.sh`
  (added here) from the project root, then invoking the installed scripts by
  absolute path for the campaign (both workspaces, campaign-init, suite,
  evidence, scored-check, select, inventory-update, verify, record).
- Checklist (line 387) and preflight item: add the install step so a reviewer
  sees it ran before spend.
- Add `skills/retrieval-testing-skills/scripts/install-harness.sh` resolving the
  canonical harness at `<skill-dir>/../../tools/test-harness` and calling its
  installer against the project root.

Follow `skills/writing-skills/SKILL.md` conventions for the edits.

## Definition of Done

- [ ] `scripts/install-harness.sh` in the skill dir installs
      `skills-workspace/test-harness/` in a scratch project root and exits 0.
- [ ] `SKILL.md` names only the installed harness path; no `tools/test-harness`
      reference remains in it.
- [ ] A scratch project with the skill but no `tools/` at repo root passes the
      skill's documented preflight (`evaluator.py check --harness opencode`) and
      both `workspace-manager.sh init --prefix retrieval-test` calls from the
      installed copy.
- [ ] The skill's checklist includes the install step.

## Links
RELATED TO: 002_trigger-testing-skills-install.md, 003_shape-testing-skills-install-a.md, 005_pressure-testing-skills-instal.md
