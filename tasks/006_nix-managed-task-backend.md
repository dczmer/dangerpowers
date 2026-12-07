---
title: replace custom tasks.py tracker with a nix-managed task backend
type: task
state: draft
author: pi worker
created: 2026-12-02
updated: 2026-12-02
tags: [tooling, tracker]
---

# replace custom tasks.py tracker with a nix-managed task backend

## Why
The task tracker is a ~2,200-line bespoke CLI
(`skills/tracking-tasks/scripts/tasks.py`, vendored into projects as
`tasks/tasks.py`) that we maintain, test (295 unittest cases), and
upgrade by hand. A maintained, nixpkgs-packaged task tool (dstask or
taskwarrior) would replace that maintenance burden with a dependency
pinned in `flake.nix`, and the skill would shrink to conventions plus
workflow guidance.

## How
Evaluate dstask vs taskwarrior first (see Open Questions), then:
- Add the chosen tool to the dev shell in `flake.nix`.
- Rewrite `skills/tracking-tasks/` around the tool: SKILL.md
  conventions (states, linking, subtask/parent model) mapped onto its
  primitives; drop `scripts/tasks.py` and `templates/`.
- Decide the fate of the installed `tasks/` corpus in this repo
  (migrate to the tool's native storage, or keep markdown files as
  the storage format if the tool supports it).
- Recent additions (chain `check` gate, closure rules, `--json`,
  `close`) were built for an external pipeline gate; confirm the
  replacement can express them or record what is lost.

## Definition of Done
- [ ] Backend chosen and documented (dstask vs taskwarrior, with rationale)
- [ ] Tool provided via `flake.nix`; `skills/tracking-tasks/` rewritten
      against it with no custom CLI remaining
- [ ] Existing `tasks/` corpus migrated or an explicit keep/drop
      decision recorded

## Open Questions
- "dtask" as named in the request: the packaged tool appears to be
  `dstask` (nixpkgs) — confirm that is the intended tool.
- Which backend: dstask (git-native, single binary) vs taskwarrior
  (mature, larger ecosystem) — needs a hands-on comparison against the
  skill's lifecycle rules (draft/open/in-progress/complete/invalid,
  parent/subtask, link tokens).
- Do downstream projects that vendored `tasks/tasks.py` (e.g. the
  pipeline that motivated the recent `check`/`--json` work) migrate
  too, or keep the frozen CLI?

## Links
<!-- RELATED TO: / DUPLICATES: / DEPENDS ON: / INVALIDATES: + filenames -->
