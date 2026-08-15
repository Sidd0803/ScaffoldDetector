#!/usr/bin/env bash
set -euo pipefail

if [[ -f gcp/project.env ]]; then
  # shellcheck disable=SC1091
  source gcp/project.env
fi

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID or source gcp/project.env}"
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:-scaffold-review}"
JOB="${JOB:-scaffold-audit-job}"
BUCKET="${BUCKET:-gs://${PROJECT_ID}-scaffold-audit}"
REPOSITORY="${REPOSITORY:-scaffold-audit}"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPOSITORY}/${SERVICE}:latest"
ALLOW_UNAUTHENTICATED="${ALLOW_UNAUTHENTICATED:-true}"
PERMIT_CSV_LOCAL="${PERMIT_CSV_LOCAL:-nyc_scaffold_permit_records_legacy_raw_sh_sf.csv}"
BUILD_MODE="${BUILD_MODE:-auto}"

if ! gcloud projects describe "${PROJECT_ID}" --format="value(projectId)" >/dev/null; then
  echo "Cannot access project ${PROJECT_ID}. Run scripts/preflight_gcp.sh after refreshing gcloud auth."
  exit 1
fi

if [[ ! -f "${PERMIT_CSV_LOCAL}" ]]; then
  echo "Missing permit CSV: ${PERMIT_CSV_LOCAL}"
  exit 1
fi

gcloud config set project "${PROJECT_ID}"
gcloud services enable run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com aiplatform.googleapis.com storage.googleapis.com bigquery.googleapis.com
gcloud artifacts repositories create "${REPOSITORY}" \
  --repository-format=docker \
  --location="${REGION}" \
  --description="NYC scaffold audit containers" || true
gsutil mb -p "${PROJECT_ID}" -l "${REGION}" "${BUCKET}" || true
gsutil -m cp "${PERMIT_CSV_LOCAL}" "${BUCKET}/data/permits.csv"
build_with_cloud_build() {
  gcloud builds submit --tag "${IMAGE}"
}

build_with_local_docker() {
  gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet
  docker build -t "${IMAGE}" .
  docker push "${IMAGE}"
}

if [[ "${BUILD_MODE}" == "cloudbuild" ]]; then
  build_with_cloud_build
elif [[ "${BUILD_MODE}" == "docker" ]]; then
  build_with_local_docker
else
  if ! build_with_cloud_build; then
    echo "Cloud Build failed; falling back to local Docker build/push."
    build_with_local_docker
  fi
fi
gcloud run jobs delete "${JOB}" --region "${REGION}" --quiet || true
gcloud run jobs create "${JOB}" \
  --image "${IMAGE}" \
  --region "${REGION}" \
  --tasks 1 \
  --memory 2Gi \
  --cpu 2 \
  --task-timeout 3600 \
  --max-retries 1 \
  --command python3 \
  --args="-m,scaffold_audit.pipeline,--live" \
  --set-env-vars "GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GCP_LOCATION=global,DETECTOR_MODE=gemini,PERMIT_CSV=${BUCKET}/data/permits.csv,GCS_OUTPUT_URI=${BUCKET}/runs/latest,MATCH_RADIUS_M=200,DETECTOR_WORKERS=8"

deploy_auth_flag=()
if [[ "${ALLOW_UNAUTHENTICATED}" == "true" ]]; then
  deploy_auth_flag=(--allow-unauthenticated)
else
  deploy_auth_flag=(--no-allow-unauthenticated)
fi

gcloud run deploy "${SERVICE}" \
  --image "${IMAGE}" \
  --region "${REGION}" \
  --memory 1Gi \
  "${deploy_auth_flag[@]}" \
  --set-env-vars "GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GCP_LOCATION=global,RUN_GCS_URI=${BUCKET}/runs/latest"

echo "Run the one-shot audit with:"
echo "gcloud run jobs execute ${JOB} --region ${REGION} --wait"
