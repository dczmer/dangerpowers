---
check: spec-kit
applies-when: test -d .specify || ls .github/skills/speckit-* 2>/dev/null
---

# Check module: spec-kit

Signals → customization mechanisms for Spec Kit projects. Distilled from `.tmp/spec-kit-guide.md` (the full guide stays the source of truth for detail; re-verify command names against live docs before acting).

## TOC

- Core-path signals (§1)
- Resolution signals (§2)
- Extension signals (§3)
- Preset signals (§4)
- Workflow signals (§5)
- Observation → mechanism cheat sheet (§6)
- Verification commands (§7)

## 1. Core-path signals

Core flow: `/speckit-constitution` → `specify` → `clarify` → `plan` → `checklist` → `tasks` → `analyze` → `implement` → `converge`. Shorter path for small features: `specify` → `plan` → `tasks` → `implement` → `converge`. Clarify/checklist/analyze are composable quality gates; skipping them is a deliberate tradeoff.

- Jumping to `plan`/`implement` on an ambiguous spec → recommend the full path or a `clarify` step.
- Spec contains tech-stack decisions → that content belongs in `plan`, not `specify`.
- `git checkout` used to switch features → active feature is `.specify/feature.json`, not the branch.
- Constitution never established → drift between features; recommend a one-time `/speckit-constitution`.
- `converge` never run → incomplete features ship; recommend the converge/implement loop.

## 2. Resolution signals

Templates/commands/scripts resolve: project-local overrides (`.specify/templates/overrides/`) > enabled presets > enabled extensions > core defaults. Composition strategies `replace`/`prepend`/`append`/`wrap`/`replace-section` are preset-only; extension contributions are always `replace`.

- Core files in `.specify/templates/` edited directly → fragile; recommend an override or preset instead.
- Hand-copied template duplicating core with small changes → `append`/`replace-section` preset tracks upstream better.
- Unexpected output after install/remove → inspect the winner with `resolve`/`artifact info` before blaming a component.

## 3. Extension signals

- Manual copying of artifacts into Jira/Linear/GitHub → install or build an integration extension (bundled `github` converts `tasks.md` to issues).
- Same manual step run right after `/speckit-tasks` or `/speckit-plan` → encode it as an `after_*` hook in an extension, not memory.
- Environment setup repeated at session start → runtime-event extension (`session_start`).
- `spec.md`/`plan.md`/`tasks.md` edited by convention → formalize as an extension command.
- Config edited per-machine → split committed `<ext>-config.yml` / gitignored `local-config.yml` / `SPECKIT_<EXT>_*` env vars.

## 4. Preset signals

- Same section re-added to specs/plans every session (compliance block, sign-off) → `append`/`replace-section` preset.
- Agent terminology corrected repeatedly → terminology preset instead of repeated prompting.
- A standard enforced by reviewer comments every time → move it into the template structurally via preset.
- One project-specific tweak nobody else needs → `.specify/templates/overrides/`, not a preset.

## 5. Workflow signals

- The same multi-command sequence typed manually session after session → author/install a workflow; add gates where review actually happens.
- Interactive gates block CI → verdict inputs + `workflow resume`.
- "After implement we always run X" → overlay `insert_after` on the bundled `speckit` workflow, or fill a `slot`.
- A long process restarted from scratch after interruption → workflows' checkpoint/resume.

## 6. Observation → mechanism cheat sheet

| Observation in transcript | Recommended mechanism |
|---|---|
| Manual repetition of a step after a core command | Extension hook (`after_*` event) |
| Environment/setup repeated at session start | Extension runtime event (`session_start`) |
| Copying artifacts into an external system | Extension (bundled `github`, third-party, custom) |
| Same content added to specs/plans every time | Preset (`append`/`prepend`/`replace-section`) or override |
| Terminology/structure repeatedly corrected | Preset (command or template override) |
| Org standard enforced in review comments | Preset enforcing it structurally |
| One project-specific tweak | `.specify/templates/overrides/` |
| Core template files edited in place | Move change into override/preset layer |
| Multi-step sequence typed manually | Workflow |
| Interactive gates block CI | Verdict inputs + `workflow resume` |
| "After implement we always run X" | Workflow overlay (`insert_after`) or slot fill |
| Needed step behavior doesn't exist | Custom workflow step package |
| Whole role assembles the same component set | Bundle |
| Commands missing or wrong syntax in the agent | Integration/layout issue |
| Feature confusion across branches | `.specify/feature.json` / `SPECIFY_FEATURE_DIRECTORY` (core behavior) |

## 7. Verification commands

```
specify version                          # compatibility baseline
specify extension list                   # installed extensions, status
specify preset list / resolve <name>     # preset stack, winning layer
specify artifact info <name> --json      # full artifact stack
specify workflow status [run_id]         # runs and state
specify workflow resolve <workflow-id>   # base + overlays composed
cat .specify/feature.json                # active feature
cat .specify/extensions.yml              # installed extensions + hook wiring
```

Community catalogs are discovery channels, not audits; scripts and step packages execute with your privileges — vet before installing. Never commit secrets: use `SPECKIT_<EXT>_*` env vars and gitignored `local-config.yml`.
