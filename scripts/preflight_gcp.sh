#!/usr/bin/env bash
set -euo pipefail

if [[ -f gcp/project.env ]]; then
  # shellcheck disable=SC1091
  source gcp/project.env
fi

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID or source gcp/project.env}"
REGION="${REGION:-us-central1}"

echo "Checking gcloud auth..."
if ! gcloud auth list --filter=status:ACTIVE --format="value(account)" | grep -q .; then
  echo "No active gcloud account. Run: gcloud auth login"
  exit 1
fi

if ! gcloud projects describe "${PROJECT_ID}" --format="value(projectId)" >/dev/null; then
  echo "Cannot access project ${PROJECT_ID}."
  echo "If your token is stale, run:"
  echo "  gcloud auth login"
  echo "  gcloud auth application-default login"
  exit 1
fi

gcloud config set project "${PROJECT_ID}" >/dev/null

echo "Project:"
gcloud projects describe "${PROJECT_ID}" \
  --format="table(projectId,projectNumber,name,lifecycleState)"

echo
echo "Active account:"
gcloud auth list --filter=status:ACTIVE --format="value(account)"

echo
echo "Checking required commands..."
for command in gcloud gsutil; do
  if ! command -v "${command}" >/dev/null; then
    echo "Missing ${command}"
    exit 1
  fi
  echo "ok ${command}"
done

echo
echo "Required APIs that will be enabled by deploy:"
printf '%s\n' \
  run.googleapis.com \
  artifactregistry.googleapis.com \
  cloudbuild.googleapis.com \
  aiplatform.googleapis.com \
  storage.googleapis.com \
  bigquery.googleapis.com

echo
echo "Preflight passed for ${PROJECT_ID} in ${REGION}."

