# NYC Scaffold Audit Prototype

This is a GCP-ready prototype for a one-shot audit of NYC sidewalk sheds and scaffolds.
It starts from NYC DOT traffic camera images, runs a Gemini scaffold detector, matches detections against DOB scaffold permit records, and creates a review queue of candidate cases.

## Current Data

- `frames-rain/`: local cache of 964 NYC DOT camera snapshots.
- `nyc_scaffold_permit_records_legacy_raw_sh_sf.csv`: scaffold-related DOB permit records with coordinates.
- `nyc_expired_scaffold_permit_records_legacy_2026-08-07.csv`: expired/lapsed scaffold permit subset as of 2026-08-07.
- Live DOT camera metadata: `https://webcams.nyctmc.org/api/cameras/`.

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

- `visible_lapsed_scaffold`: scaffold detected near an expired/lapsed permit.
- `visible_no_nearby_permit`: scaffold detected without a nearby permit match.
- `visible_active_permit`: scaffold detected near an active permit.
- `lapsed_permit_no_visual`: lapsed permit near the camera but no scaffold detected.
- `ambiguous_scaffold`: uncertain detector result that should be reviewed.

These are candidate cases for human review, not final violation determinations.
