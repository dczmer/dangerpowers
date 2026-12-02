---
title: "testing skills: maintain a project-local install of the test harness"
type: task
state: open
author: pi worker
created: 2026-12-01
updated: 2026-12-01
priority: medium
tags: [testing, harness, skills]
---

# testing skills: maintain a project-local install of the test harness

## Why

The four testing skills all point at one canonical harness checkout:

- `skills/trigger-testing-skills/SKILL.md:15` — "the shared harness scripts at
  the repo-root `tools/test-harness/` directory".
- `skills/shape-testing-skills/SKILL.md:39`, `skills/retrieval-testing-skills/SKILL.md:22`,
  `skills/pressure-testing-skills/SKILL.md:47` — "live in `tools/test-harness/`
  …, invoked from this skill's resolved directory".
- The same paths appear in runnable snippets: `uv run python tools/test-harness/evaluator.py
  inventory-update` (shape:345), `sys.path.insert(0, 'tools/test-harness')`
  (shape:270, pressure:565).

That resolves only inside dangerpowers, and only when the skill dir sits one
level under the directory that also holds `tools/`. A registered skill can live
under `<root>/.agents/skills/<name>` or `<root>/.opencode/skills/<name>`, so the
relative harness path is whatever the consuming project happens to have — usually
nothing. Preflight (`evaluator.py check`, `workspace-manager.sh init`/`sync`)
then fails before any spend, and `uv run` presumes the consumer is a uv project.

`tracking-tasks` already solved this shape: the skill ships `scripts/tasks.py`,
is run from the project root, and installs a project-local artifacts dir
(`tasks/tasks.yaml` + CLI + templates) that the skill uses from then on, with
`init` as the upgrade path for a stale copy. This task gives the harness the
same install/upgrade contract. Chosen layout (user decision): the canonical copy
stays at repo-root `tools/test-harness/`; the installed copy lives at
`<source-root>/skills-workspace/test-harness/`.

## How

Shared piece (this task, not any single subtask):

1. Add an installer to the canonical harness — an idempotent `install`
   subcommand or `tools/test-harness/install.sh` — that copies
   `evaluator.py`, `workspace-manager.sh`, `src/**`, and the harness's
   own guard/agent assets into `<source-root>/skills-workspace/test-harness/`.
   Re-running upgrades a stale copy and reports what changed, mirroring
   `cmd_init` in `skills/tracking-tasks/scripts/tasks.py:870`.
2. Version the copy so a skill can tell an installed harness from a newer
   canonical one (the stale-copy trap `tracking-tasks` documents: an installed
   copy cannot replace itself).
3. Record how a skill finds the canonical harness when it is registered from
   this repo (`<skill-dir>/../../tools/test-harness`) versus vendored, and make
   the installer fail with an exact message when neither resolves.

Per-track piece: one subtask each (002–005), covering that skill's forwarder
script, its Overview/quick-reference/preflight text, and its runnable snippets.

Constraints:

- The harness is stdlib-only (no third-party imports in `evaluator.py`,
  `src/`, `src/tracks/`), so installed copies run under `python3`; drop the
  `uv run` prefix and the `sys.path.insert(0, 'tools/test-harness')` snippets
  that assume a repo checkout.
- `workspace-manager.sh sync` reads the skill from `<source>/skills/<skill>`
  (workspace-manager.sh:101,153), which constrains what "source root" means for
  the installer; do not silently re-derive it differently per track.
- Skill edits follow `skills/writing-skills/SKILL.md` conventions.

## Definition of Done

- [ ] Installer run from a project root creates
      `<source-root>/skills-workspace/test-harness/` with `evaluator.py`,
      `workspace-manager.sh`, and `src/`; re-running it upgrades a stale copy
      and says so.
- [ ] All four skills invoke only the installed copy; `rg -n "tools/test-harness"
      skills/{trigger,shape,retrieval,pressure}-testing-skills/SKILL.md` finds
      no runnable path outside the installer's source-of-truth description.
- [ ] A scratch project (skill dir present, no `tools/` at repo root) completes
      `evaluator.py check --harness <h>` from the installed copy under `python3`.
- [ ] `./tasks/tasks.py validate` reports no errors and all subtasks are complete.

## Open Questions

- Should the installed `skills-workspace/test-harness/` copy be committed (as
  `tracking-tasks` commits `tasks/tasks.py`) or gitignored like the campaign
  dirs? `.gitignore` currently keeps `skills-workspace/**` except
  `campaign-*/*`, so today it would be committed by default.

## Subtasks
- [ ] 002_trigger-testing-skills-install.md — trigger-testing-skills: install and use the project-local harness copy
- [ ] 003_shape-testing-skills-install-a.md — shape-testing-skills: install and use the project-local harness copy
- [ ] 004_retrieval-testing-skills-insta.md — retrieval-testing-skills: install and use the project-local harness copy
- [ ] 005_pressure-testing-skills-instal.md — pressure-testing-skills: install and use the project-local harness copy

## Links
- (no external links; subtasks are listed above)
