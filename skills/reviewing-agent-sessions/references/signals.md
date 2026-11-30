# Signal Catalog

`detect.py` detects; the enrichment pass classifies. Load this file during sweep/spotlight/batch enrichment passes.

## A. Mechanical signals (detect.py)

| Signal | Fires when | Fingerprint | False-positive notes |
|---|---|---|---|
| error-rate | ≥3 errors and ≥20% of tool results fail | `error-rate:<tool>` | Expected errors (probing paths, exploratory commands) — filter in enrichment |
| retry-cluster | ≥3 same-shape calls within 6 consecutive calls, ≥1 failing | `retry-cluster:<tool>:<shape>` | Deliberate polling loops — filter in enrichment |
| oversized-never-referenced | ≥20KB tool result whose target never reappears in later calls or user text | `oversized-read:<name>` | Result may have been read in-context and used silently — check drill-down before proposing |
| re-read-file | same path read ≥3 times (read tool or `cat`) | `re-read:<path>` | Legitimate re-reads after edits — check intervening writes |
| repeat-command | same bash shape ≥4 times | `repeat-command:bash:<shape>` | Build/test loops are fine; look for automation gaps instead |
| sequential-calls | ≥3 independent single `read` calls issued one per turn | `sequential-calls:read` | Weak signal alone; matters when files were known up front |
| user-correction | a correction phrase (catalog below) in a user message | `user-correction:<slug>` | Noisy by design; enrichment decides whether a real correction happened |
| skipped-verification | success claim in assistant text, no test/lint command before the next user turn | `skipped-verification:<claim>` | Only counts when the claim is checkable (tests/lint/build) |

### Correction phrase catalog (user messages)

- `no,` / `no.` at message start
- `not what i asked`
- `i already said` / `i already told you` / `i already mentioned`
- `use X not Y` / `prefer X rather than Y`
- `stop doing|using|running`
- `you keep`
- `that's wrong`, `wrong,` / `wrong.`

Fingerprint slug: `use X not Y` extracts `x-not-y`; otherwise the first three lowercase keywords.

## B. Inferential signals (enrichment pass)

Run these over the extract arc. Label every claim with exactly one kind: **observation** / **verified fact** (grounded in an external signal: exit code, test run, user statement) / **decision** / **preference** / **hypothesis** (labeled visibly, never upgraded silently) / **reusable procedure** / **open question**.

### Mad/Sad/Glad attention prompts

- Mad: what caused avoidable friction — retries, corrections, wasted tool calls, re-reads?
- Sad: what intended benefit went unmet — a check that existed but wasn't wired in, a skill that didn't trigger?
- Glad: what worked under which conditions — a smooth first success can justify a bounded reusable procedure.

A justified no-op is a valid outcome. Never invent findings to fill a quota; repetitions of the same statement are not independent confirmations.

### Reusable-learning signals

- **Hard-won technique**: a technique discovered through failed attempts → candidate `new-skill` or `skill-update`.
- **Proactive improvement**: the environment was improved unprompted → candidate rule or guardrail to keep it.
- **Dug-out knowledge**: information that took >3 tool calls to find → candidate navigation pointer.
- **Review-issue learning**: feedback that generalizes beyond this session's code.
- **Skill friction**: a correction or retry traceable to a specific skill instruction (or gap): triggering, missing guidance, wrong guidance, over-specification, missing tool. Propose the actual SKILL.md text.
- **Pruning candidate**: prose contradicted by the transcript, or a no-op instruction. A candidate, not a verdict — one session cannot prove a rule useless.

### False-positive filtering

Drop pre-pass findings when the drill-down shows: expected errors, deliberate retries (documented polling), one-off experiments, or repetition that was clearly necessary. Keep the evidence ids even for filtered findings in the report's "filtered out" list.

### Coverage honesty

Subagent cost attribution, truncated assistant turns, compacted-away entries, and off-path branches are coverage limits — report them as limits, never convert them into "no problem" or "no wasted dispatches".

### Batch aggregation rules

Occurrences within one session count once per fingerprint; the same fingerprint across N sessions counts N. Only clusters with recurrence (≥2 sessions), severity, or a clean win survive to proposals.
