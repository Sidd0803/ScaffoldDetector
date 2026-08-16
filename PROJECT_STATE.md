# Project State

Last updated: 2026-08-16 16:35 EDT (verified against working tree, tests and
the live fleet — not carried forward from conversation)

## Current Objective

Audit NYC sidewalk sheds by **duration**, leading with DOB permit records and
using camera imagery only to corroborate. Read [SPEC.md](SPEC.md) before
changing behaviour — it holds the locked decisions, the case categories, the
language rules and the non-goals.

Phases 0–2 and 4 are done. Phase 3 (camera corroboration) is staged but
**blocked on a credential** — see Blockers.

## Recent Progress

Verified at this checkpoint: branch `main`, 17 commits ahead of `origin/main`,
**245 tests pass** (`pytest tests/ -q`, 14.1s), no lifetime spend ledger exists
in `data_cache/`, so **no API call has ever been made and spend is $0.00**.
No code has changed since the previous checkpoint — the last commit is
`94b7aed`, 12:12 local. This entry re-verifies rather than reports new work.

- **Phase 0–1** — `SPEC.md`, then the permit timeline core. `2jy7-cddj` turned
  out to be unusable (a saved view over BIS data frozen at 2020, whose stored
  query 400s), so `rbx6-tga4` is primary. Run: `runs/phase1-citywide/`.
- **Phase 2** — spend guardrail, batched `ClaudeDetector`, Tier 0 hygiene.
  The old Vertex AI detector was deleted; its credential is dead.
- **Phase 4** — site dossier UI (`scaffold_audit/review_app.py`) with
  provenance, per-site uncertainty, and the spend ledger given real estate.
- **Eval scaffolding** — labelling tool (`scaffold_audit/labeller.py`) and the
  55-frame A/B/C sample design (`scaffold_audit/sampling.py`). Both complete;
  drawing needs screen output.

Current headline figures live in `runs/phase1-citywide/run_meta.json` — read
them from there rather than trusting any number quoted in conversation.

## Decisions

Full rationale in `SPEC.md`; these are the ones that constrain future work.

- **Elapsed, not permitted, coverage is the headline.** 73% of in-force permit
  windows run past today. Every threshold, priority score and ranking uses
  `elapsed_coverage_days`.
- **Priority is derived from the site**, not `min()` over per-category
  constants — the old scheme made `low` unreachable by construction.
- **No accuracy or precision claims until labels exist**, and intervals rather
  than bare percentages once they do.
- **Language rules bind repo-wide** with per-line `spec-rule-text` exemptions,
  enforced by `tests/test_language_rules.py`.
- **Joined populations get honest labels** — "shed-covered buildings whose
  latest facade filing is X", never "SWARMP buildings". Only 4,470 of 9,789
  covered buildings match any FISP filing.
- **Sample B is records-as-sampling-frame, not ground truth.** Sample C is
  positives-only and excluded from every published number. Building-level
  camera claims are permitted only at the 92 single-site cameras.
- **Spend is capped in code**: $2/run, $20 lifetime, hard abort before the
  first request. Ledger tracks a commit/settle lifecycle because the Batches
  API commits money at submit and settles up to 24h later.

**The failure mode this project has hit four times** — correct-looking code
producing a plausible result because nothing exercised the actual claim: a join
matching 12 of 964, Tier 0 rules final but unwired, a test asserting a type
check instead of its named property, and a log line reporting intent as action.
When adding a test that guards a *property* rather than a return value, pair it
with a negative case proving it goes red.

## Active Work

Nothing in flight. All work is committed. The only uncommitted changes are the
human's own `CLAUDE.md` edit (adds the **State Skills** section, documenting
`/document-state` and `/checkpoint-for-restart`) and this untracked
`PROJECT_STATE.md`. The state skills themselves live at user level in
`~/.claude/skills/`, not in this repo — an earlier note claiming an untracked
`skills/` directory here was wrong; no such directory exists.

Roles, confirmed live via `ccs ls` at 16:33: `builder` (this session),
`main`, `researcher`, `researcher2` and `reviewer` are all running against
`~/Desktop/hackathon`. **builder** is the only agent that edits files.
`researcher`, `researcher2` and `reviewer` have all delivered and are idle —
their output is absorbed into `SPEC.md` and the sample design, nothing pending.
`main` is a read-only coordinator. (The five `cr-*` sessions belong to an
unrelated project in `~/Desktop/career`.)

## Open Questions / Blockers

- **BLOCKER: no Anthropic credential in this environment.** Re-checked at this
  checkpoint: `ANTHROPIC_API_KEY` is still unset, and there is no `ant` CLI
  (the `ant` on PATH is Apache Ant). This
  blocks `count_tokens`, the Haiku screen, and therefore the sample draw and the
  human's labelling. Everything downstream is staged and ready. The human sets
  this in the session directly; **no key value belongs in this file.**
- **Unverified:** the 28×28-patch image-token formula has been reasoned about
  from documentation by two people but never measured. Settle it with
  `count_tokens` against real frames; if it disagrees with the offline
  estimator, **the estimator moves, never the guardrail.**
- **Not started, needs a decision first:** weekly DOT camera re-capture would
  be a recurring scraper against a city endpoint. Terms of use and rate limits
  must be checked before anyone builds it.
- **Housekeeping:** `runs/` holds 15 directories, most of them stale smoke runs
  (`smoke`, `smoke-dedup`, `spy`, `rv-check`, `rv-final`, three timestamped
  dirs from today, and others). `runs/phase1-citywide/` and `runs/phase2-mock/`
  are the only live ones. `runs/` is gitignored, so this is disk clutter, not a
  repo problem.

## Next Actions

Do these **in order** once the credential lands — the sequence matters.

1. **`count_tokens`** against real frames at each corpus resolution
   (352×240, 720×480, 1920×1080, 3840×2160) on both Haiku 4.5 and Opus 5.
   Free. Report measured numbers against the 186.0 / 216.1 offline estimates.
   Note: after the Tier 0 downscale every frame tokenises identically on both
   model tiers, so the tier distinction is moot in practice here.
2. **Haiku screen** over the kept frames, batched, ~$0.64. Inside the cap.
3. **STOP. Report the label distribution to `main` before drawing any sample.**
   If model-`uncertain` exceeds ~20% of kept frames, halt and go back to
   `researcher2` — the strata will not partition the corpus. This is a hard
   gate, not a formality.
4. **Opus on the Haiku-POSITIVE set only**, ~$0.68. The full-corpus Opus pass
   (~$3.22) is deliberately held in reserve for a diagnosed recall problem.
5. **Draw the sample** and hand the human 55 frames to label.

Before the first real batch: confirm `data_cache/spend_ledger_lifetime.json` is
absent or genuinely $0.00, so the first real figure does not sit beside a mock
artifact. **Verified absent at 16:35 EDT** — `data_cache/` holds only Socrata
response caches.

## Useful Commands

```bash
source .venv/bin/activate

# Tests — the fastest check that nothing is broken
python -m pytest tests/ -q

# Citywide duration report (records only, $0, ~90s cold / instant cached)
python -m scaffold_audit.duration_report --as-of 2026-08-16

# Vision screening. DETECTOR_MODE=mock spends nothing and makes no visual claim.
python -m scaffold_audit.pipeline --run-id demo
DETECTOR_MODE=claude MAX_SPEND_USD=2.00 python -m scaffold_audit.pipeline

# Dossier UI
RUN_DIR="$(pwd)/runs/phase1-citywide" uvicorn scaffold_audit.review_app:app --port 8080

# Labelling tool (placeholder sample until the real draw exists)
python -m scaffold_audit.labeller --build-placeholder-sample 60
python -m scaffold_audit.labeller --sample label_sample.json

# Verified state
git log --oneline -5 && git status --short --branch
python -c "import json;print(json.load(open('runs/phase1-citywide/run_meta.json'))['summary'])"
```

## File Pointers

| What | Where |
|---|---|
| Product decisions, categories, language rules, non-goals | `SPEC.md` |
| Coverage timelines, the three duration metrics | `scaffold_audit/timeline.py` |
| Case categories and site priority | `scaffold_audit/categories.py` |
| Spend guardrail (commit/settle lifecycle, format versioning) | `scaffold_audit/spend.py` |
| Pinned model rates with per-entry provenance | `scaffold_audit/pricing.py` |
| Tier 0 hygiene and the frozen frame manifest | `scaffold_audit/frames.py` |
| Eval sample design (A/B/C, 55 frames) | `scaffold_audit/sampling.py` |
| Repo-wide language/confidence enforcement | `tests/test_language_rules.py` |
| Latest records run | `runs/phase1-citywide/` |
