# Routing: destination taxonomy and heuristics

Load this file during the proposal pass. Route every finding to **exactly one** destination — authority first ("who owns this truth?"), then enforceability (gate > LLM-judged check > prose), then reach.

## Destinations

| Destination | When | Materializes as | Applied how |
|---|---|---|---|
| `deterministic-guardrail` | pattern-checkable rule; mechanical violation | script, linter config, pre-commit/CI change | applied on approval |
| `skill-update` | existing skill wrong/weak/under-triggering/over-specified | diff to `skills/<name>/SKILL.md`, conforming to writing-skills | applied on approval |
| `new-skill` | repeatable multi-step playbook no skill covers | scaffold per writing-skills + repo layout | applied on approval |
| `project-rule` | repo-scoped always-on constraint | proposed diff for repo `AGENTS.md`; keep it small — pointer over prose | **user applies** (diff only) |
| `personal-rule` | cross-project user preference or harness behavior | proposed diff for `~/.pi/agent/AGENTS.md` | **user applies** (diff only) |
| `harness-config` | pi/opencode settings, hooks, plugin behavior | specific config edit | applied on approval |
| `docs-update` | `docs/` wrong/stale/missing | proposed diff; README.md is never touched | applied on approval |
| `canonical-source` | truth owned outside the agent system (upstream docs, code) | patch/PR to the owner; keep only a reference + agent-specific delta here | patch/PR |
| `check-module suggestion` | applicable ecosystem with repeated friction | the exact file to create/edit (hook, preset, workflow) with content | applied on approval if in-repo, diff-only otherwise |
| `task` | real improvement, not actionable now / needs a decision | task via the tracking-tasks skill | applied on approval |
| `acknowledge` | one-off, no systemic fix | recorded in the findings store only | recorded |

## Heuristics

- **Authority first**: route to whoever owns the truth. A finding about upstream documentation is `canonical-source`, not a local note.
- **Enforceability**: if a check can catch it, it is not prose. When CI catches a mechanical issue that a hook could have caught, the absent hook is the bug. Do not contort judgment calls into brittle regexes.
- **Reach as a pair**: a gate reaches one repo; prose reaches every repo the skill touches. Resolving "both" means a gate in the repo plus the recipe in the skill — still two proposals, one per destination.
- **If a check already exists but isn't wired in**, the finding is "connect it", not "build a new one".
- **Pruning is first-class**: obsolete, contradicted, or no-op instructions are proposed for removal with the same evidence discipline. A deletion candidate is not a verdict.
- **One-off corrections** ("use bun here") with no recurrence route to `acknowledge`, not a rule. An explicit user decision can be enough on its own.

## Guardrail calibration (required before proposing)

Run the candidate predicate over the transcript's real commands and report: firing rate, whether the incident is among the hits, and must-not-fire cases. Content-matching predicates need a negative corpus wider than one transcript.

## Overflow rule

More than 10 qualifying findings: rank by recurrence-sessions > severity > clean-win, keep the top 10, and record the rest in the findings store as `deferred` so they surface next run.

## Apply mechanics

- Direct apply on approval: `deterministic-guardrail`, `skill-update`, `new-skill`, `docs-update`, `harness-config`, `check-module suggestion` (in-repo), `task`. Git is the rollback (`git revert`).
- Diff-only for the user to apply: `project-rule`, `personal-rule`, anything README-adjacent, out-of-repo `check-module suggestion`.
- After an accepted change lands, append status `landed` to the store. Skill-changing proposals carry an eval stub: run the repo's shape/pressure testing skills against the changed skill first.
