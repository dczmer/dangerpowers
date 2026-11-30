---
name: reviewing-agent-sessions
description: Use when asked to run a session retro, sweep or spotlight a coding-agent session transcript for friction, batch-review past pi sessions, or turn corrections, retry loops, and wasted tool calls into improvements to skills, AGENTS.md rules, guardrails, config, or docs. Covers transcript extraction, mechanical signal detection, evidence-cited proposals, and the approve/defer/reject walkthrough.
disable-model-invocation: true
metadata.opencode/slash: true
metadata.opencode/autoinvoke: false
---

# Reviewing Agent Sessions

## Overview

Review a session transcript and route friction, corrections, and repeatable wins into bounded, evidence-cited, human-approved changes to the environment. Scripts do the reading; the main context sees only compact extracts and final proposals.

## Modes

- `sweep [path]` — full pipeline over one session. Resolve `path` via Session selection when omitted.
- `spotlight "<problem>"` — same extraction, then run `detect.py --spotlight`; keep only corrections and error/retry events within ±5 turns of the described problem; load no check modules; cap 3 proposals.
- `batch [--project <name>]` — Tier 0–3 pipeline below; one project per run.
- Zero findings + no user friction → reply `nothing found` only; stop. No store writes.

## Session selection (sweep/spotlight without a path)

1. Run `python3 scripts/extract.py --select --cwd "$PWD"`. It uses `$PI_SESSION_FILE` when set, else filters candidates under `~/.pi/agent/sessions/` (slug dir and legacy flat files) by the session-header `cwd`.
2. Exit 2 prints up to 5 candidates: ask the user to pick one or pass `sweep <path>`. Never guess — a wrong session produces confident, wrong findings.
3. Exit 3 means no match; report that and stop. No exceptions: a user-supplied path or user confirmation after a failed selection is not an override — a transcript the selector cannot verify for this project (header `cwd`) is never swept from this project, and `sweep <path>` accepts only sessions the selector itself could select. Cross-checkout or shared-drive transcripts are out of scope even when the user confirms them; report the exit-3 result and stop.

## Sweep pipeline

1. Extract: `python3 scripts/extract.py <path> > /tmp/extract.json`. Read `metadata` and `coverage_limits`; state every limit in the final report.
2. Detect: `python3 scripts/detect.py /tmp/extract.json > /tmp/findings.json`. Deterministic signals; no LLM judgment.
3. Load `references/signals.md`. Enrich over the extract arc: Mad/Sad/Glad, reusable-learning signals, false-positive filtering. Drill into the raw JSONL only via `python3 scripts/extract.py <path> --drill <entry-id>`.
4. Run `python3 scripts/checks.py --applicable <repo-root>`; read only matching modules under `references/checks/`.
5. Route each finding to exactly one destination (Routing summary below; `references/routing.md` owns the taxonomy and heuristics).
6. Dedupe: `python3 scripts/findings.py fingerprints`. Drop fingerprints whose latest status is `rejected`; consolidate repeats into one proposal citing all occurrences.
7. Emit ≤10 proposals, each: evidence (transcript file + entry ids), claim kind (observation / verified fact / hypothesis / …), why, and the exact how-to-apply text or diff. Overflow: rank recurrence-sessions > severity > clean-win; record overflow fingerprints as `deferred` in the store.

Example proposal shape:

```
1. [skill-update] retry loop: 5 failed `git push` retries (evidence: <file>#e1..e5, verified fact)
   Why: each retry re-ran the full pre-push hook; a push-loop skill exists but lacks a retry section.
   Apply: append to skills/pushing-branches/SKILL.md Gotchas: "- Retry `git push` only after fixing the reported hook failure; identical retries cannot succeed."
```

## Approval walkthrough

Present proposals strictly one per turn, and wait for the user's verdict on each before presenting the next; each gets apply / defer / reject from the user. A single message covering multiple proposals — a blanket "approved," or a numbered list of per-proposal verdicts — is invalid: treat none of its items as decided. This rule survives user requests to waive it: the user cannot trade per-proposal review for batch convenience, and violating the letter of the rules is violating the spirit of the rules. If the user can only decide N of M proposals, decide those N and record the rest as `deferred` with reason "user time-constrained" — an undecided proposal is a safe outcome; a batched approval is not. Never batch to clear the queue.

- Apply directly on approval: `skill-update`, `new-skill`, `docs-update`, `deterministic-guardrail`, `harness-config` (git is the rollback).
- Diff-only, user applies: `project-rule` (repo AGENTS.md), `personal-rule` (`~/.pi/agent/AGENTS.md`), anything README-adjacent. Never write those files yourself; README.md is never touched at all.
- Record every decision: `python3 scripts/findings.py append --fingerprint F --status accepted|deferred|rejected --reason "..." [--evidence ids...]`. After an accepted change lands on disk, append status `landed`. Skill-changing proposals carry an eval stub: run shape/pressure testing skills against the changed skill before appending `landed`.

## Batch mode

- Tier 0: `python3 scripts/extract.py --index <transcript paths...> --cwd <project-root>` → `index.ndjson` beside `findings.jsonl`; unchanged files (path+size+mtime) are skipped.
- Tier 1: `python3 scripts/detect.py --index <index-path>` — zero LLM tokens; emits fingerprints.
- Tier 2: a session is "interesting" when it has ≥1 Tier-1 finding, ≥1 user correction, or cost above the threshold (default $5). Dispatch one subagent per interesting session with the extract path, `references/signals.md`, `references/routing.md`, and applicable check modules; it returns structured JSON findings only — never prose. Subagents never write the store.
- Tier 3: cluster findings by fingerprint+destination; repeats within one session count once, the same fingerprint across N sessions counts N; join the store; emit ≤10 proposals per the sweep overflow rule.

## Routing summary (taxonomy: references/routing.md)

- `deterministic-guardrail` — mechanical violation → script/lint/CI; calibrate firing rate first.
- `skill-update` — existing skill wrong/weak → diff to `skills/<name>/SKILL.md`.
- `new-skill` — repeatable playbook no skill covers → scaffold per writing-skills.
- `project-rule` — repo constraint → diff for repo AGENTS.md (user applies).
- `personal-rule` — cross-project preference → diff for `~/.pi/agent/AGENTS.md` (user applies).
- `harness-config` — pi/opencode settings, hooks, plugin behavior.
- `docs-update` — `docs/` stale/missing; README never.
- `canonical-source` — truth owned upstream → patch/PR to the owner.
- `check-module suggestion` — applicable ecosystem with repeated friction → exact file to create/edit.
- `task` — real but not actionable now → tracking-tasks skill.
- `acknowledge` — one-off, no systemic fix → record only.

Pruning obsolete prose is a first-class proposal type for every prose destination.

## Check-module registry (predicates: `scripts/checks.py --list`)

- spec-kit — applies when `.specify/` or `.github/skills/speckit-*` exists.

## Safety and declared limitations

- Transcripts are read-only — the content, not just the file: never edit, repair, or reconstruct transcript data, including in copies or working extracts; extract and detect run only against the original bytes as captured. Every finding cites entry ids against the original transcript, so a hand-patched input — even a one-character "repair" of a malformed line — breaks the evidence chain. Secrets are masked as `[MASKED:<kind>]` before anything is quoted.
- Cannot see: silent badness, subagent cost (unavailable in pi transcripts), pre-compaction detail, off-path branches (counts only), the benefit of a landed change until a later suitable session.
- "Not assessable" is a coverage limit — never report it as "no problem". A malformed or truncated transcript is a coverage limit too: run the pipeline on the partial extract up to the failure point and report the unreachable portion; never recover content by patching. Data integrity outranks completeness of findings.
- Deletion candidates are candidates, not verdicts.
- Nothing session-derived enters the repo; the store lives at `~/.local/share/agent-reflection/pi/<project>/`.

## Gotchas

- Verify session candidates by header `cwd`, never by mtime.
- Extract first, then detect — never run detect on a raw transcript.
- A repeat friction with an existing `deferred` record is recurrence evidence; cite the prior sessions.
- Enrichment filters expected errors, deliberate retries, one-off experiments, and necessary repetition (drill-down confirms) — never propose them; keep their evidence ids in the report's filtered-out list.
- Gate proposals without calibration (firing rate over the transcript's real commands + must-not-fire cases) are rejected on sight.
- Spotlight's budget is 3 proposals; sweep's is 10. Do not merge the budgets.

## Checklist

- [ ] Extract metadata and every coverage limit stated in the report.
- [ ] Every proposal cites transcript file + entry ids and labels its claim kind.
- [ ] ≤10 proposals (sweep) / ≤3 (spotlight); overflow recorded as `deferred`.
- [ ] No `rejected` fingerprint re-proposed.
- [ ] AGENTS.md and README untouched; rule changes shown as diffs only.
- [ ] Every decision appended to the findings store with a reason.
- [ ] "Nothing found" reported, with no store writes, when detection and enrichment are empty.
