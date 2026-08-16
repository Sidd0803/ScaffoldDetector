# NYC Sidewalk Shed Audit

How long has that sidewalk shed been up?

The audit leads with DOB permit records and uses camera imagery only to
corroborate them. Read [SPEC.md](SPEC.md) before changing behaviour — it records
the design decisions, the ten case categories, the language rules and the
non-goals.

## Phase 1: the citywide duration report

Runs on permit records alone. No camera, no API key, no geocoding, no inference
cost.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m scaffold_audit.duration_report --as-of 2026-08-16
```

First run pulls ~177k shed permits and ~87k facade filings from Socrata and
caches them under `data_cache/` (gitignored); later runs reuse the cache unless
you pass `--refresh`. It takes about 90 seconds cold and writes `sites.json`,
`sites.csv` and `run_meta.json` to `runs/<run-id>/`.

Measured on the 2026-08-16 snapshot:

| | |
|---|---|
| buildings with coverage in force | 9,789 |
| mean current duration | 546 days |
| median current duration | 366 days |
| standing 1+ years | 10,231 |
| standing 5+ years | 286 |
| longest | 3,467 days — 9 Bruckner Boulevard, Bronx |

By default only buildings whose coverage is in force on `--as-of` are emitted; a
shed that came down in 2018 is context, not a case. Pass `--include-historical`
to see everything.

```bash
python -m pytest tests/ -q
```

## Data sources

Present tense, live:

- `rbx6-tga4` — DOB NOW: Build Approved Permits. Primary source of record.
- `xubg-57si` — DOB NOW: Safety Facades (FISP) compliance filings.

Historical only, **never valid for present-tense claims** (SPEC.md §6):

- `ipu4-2q9a` and the bundled `nyc_*.csv` exports — legacy BIS, whose shed rows
  stop at issuance 2020-05-01.
- `2jy7-cddj` — unusable. A saved view over the frozen BIS data whose stored
  query selects a dropped column, so every request returns HTTP 400.

Also present: `frames-rain/`, a local cache of 964 NYC DOT camera snapshots, and
live camera metadata at `https://webcams.nyctmc.org/api/cameras/`. Both are
Phase 3 inputs.

## Phase 2: vision screening

Screens camera frames through the Message Batches API under a hard spend cap.

```bash
# Free, deterministic, no API key. Makes no visual claim.
python -m scaffold_audit.pipeline --run-id demo

# Real screening. Aborts before the first request if the estimate does not fit.
DETECTOR_MODE=claude MAX_SPEND_USD=2.00 python -m scaffold_audit.pipeline
```

**The spend guardrail is code, not discipline.** Before each tier, the cost is
estimated from a real `count_tokens` call times the pinned rate, and the run
aborts if that estimate would breach either cap. Two ledgers are enforced:

| Cap | Default | Env var |
|---|---|---|
| Per run | $2.00 | `MAX_SPEND_USD` |
| Lifetime | $20.00 | `MAX_LIFETIME_SPEND_USD` |

The per-run ledger is written to `runs/<run-id>/spend_ledger.json` with every
estimate and every actual; the lifetime ledger lives in `data_cache/` and is
counted across runs. An unreadable lifetime ledger fails closed — if we cannot
prove we are under the cap, we do not spend. Estimates use `max_tokens` as the
output bound, so they are upper bounds rather than guesses.

Tier 0 hygiene runs first because it is free: of the 964 bundled frames, 16 are
under 8KB (camera-offline placeholders, including one group of 5 byte-identical
files), leaving 948 to screen.

Prompt caching is deliberately unused — the prompt is ~300 tokens, below the
cacheable minimum on every model here, so a breakpoint would silently never
cache while reading as an optimisation.

## Superseded: GCP deployment

The sections below describe the original camera-first prototype. The Vertex AI
detector has been removed — its credential is dead and its interface could
express neither batching nor a spend ledger. The deployment scripts still
reference it and are pending rework.

```bash
source gcp/project.env
bash scripts/preflight_gcp.sh
bash scripts/deploy_gcp.sh
```

See `gcp/runbook.md`. Set `ALLOW_UNAUTHENTICATED=false` before deploy if the
review UI should require IAM auth.

## Review UI

```bash
RUN_DIR="$(ls -td runs/* | head -1)" uvicorn scaffold_audit.review_app:app --reload --port 8080
```

Open `http://127.0.0.1:8080`.

## Case Categories

The ten current categories are defined in [SPEC.md §4](SPEC.md). The five
categories the original prototype emitted have been removed: they keyed off a
permit corpus in which 99.98% of rows read as lapsed, so "visible shed + lapsed
permit" carried no information.

These are candidate cases for human review, not determinations. No accuracy,
precision or confidence figures are reported anywhere in this tool — no labelled
evaluation set exists for it.
