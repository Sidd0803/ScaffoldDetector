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

## Phase 2+ (superseded sections below)

Everything from here down describes the original camera-first prototype and is
being reworked. The Gemini detector is scheduled for removal in Phase 2.

## Local Development Without GCP Credentials

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
bash scripts/run_local_mock.sh 100
RUN_DIR="$(ls -td runs/* | head -1)" uvicorn scaffold_audit.review_app:app --reload --port 8080
```

Open `http://127.0.0.1:8080`.

`DETECTOR_MODE=mock` is intentionally deterministic so the app can be developed before credentials are added. It does not make real visual claims.

By default the pipeline deduplicates historical permit rows and keeps the latest scaffold permit per building/work type. Set `DEDUPE_PERMITS=false` only when you want raw issuance-level matching.

## Gemini / Vertex AI Mode

Once GCP auth is available:

```bash
export GOOGLE_CLOUD_PROJECT="your-project-id"
export GCP_LOCATION="global"
export DETECTOR_MODE="gemini"
export GEMINI_MODEL="gemini-2.5-flash"
python3 -m scaffold_audit.pipeline --live
```

The app uses the Vertex AI Gemini API through `google-genai`.

## GCP Deployment

The intended demo deployment uses one container image for both the batch job and the review app.

```bash
source gcp/project.env
bash scripts/preflight_gcp.sh
bash scripts/deploy_gcp.sh
gcloud run jobs execute scaffold-audit-job --region "$REGION" --wait
```

This repo is currently configured for project `cloudrun-hack26nyc-4321` in `gcp/project.env`.

If preflight reports stale credentials, refresh them first:

```bash
gcloud auth login
gcloud auth application-default login
```

See `gcp/runbook.md` for required roles and the exact deployment flow.

The deploy script:

- enables the required APIs,
- creates an Artifact Registry Docker repository,
- creates `gs://$PROJECT_ID-scaffold-audit` if needed,
- uploads the local permit CSV to `gs://$PROJECT_ID-scaffold-audit/data/permits.csv`,
- creates a Cloud Run Job that pulls live DOT images, calls Gemini, and writes to `gs://$PROJECT_ID-scaffold-audit/runs/latest`,
- deploys the review UI pointed at that GCS run.

Set `ALLOW_UNAUTHENTICATED=false` before deploy if the review UI should require IAM auth.

## GCP Shape

- Cloud Run Job: runs `python3 -m scaffold_audit.pipeline --live`.
- Cloud Storage: stores raw DOT snapshots and optional overlay images.
- BigQuery: stores normalized cameras, permits, detections, cases, and reviews.
- Cloud Run Service: serves the human review queue.
- Vertex AI Gemini: performs scaffold detection and returns JSON bounding boxes.

## Case Categories

The ten current categories are defined in [SPEC.md §4](SPEC.md). The five
categories the original prototype emitted have been removed: they keyed off a
permit corpus in which 99.98% of rows read as lapsed, so "visible shed + lapsed
permit" carried no information.

These are candidate cases for human review, not determinations. No accuracy,
precision or confidence figures are reported anywhere in this tool — no labelled
evaluation set exists for it.
