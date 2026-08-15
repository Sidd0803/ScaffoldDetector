# GCP Runbook

Target project:

- Name: Cloud Run Hackathon NYC-4321
- Number: 170497060300
- ID: cloudrun-hack26nyc-4321

## Auth Refresh

The local `gcloud` account is present but currently has stale tokens. Refresh before deployment:

```bash
gcloud auth login
gcloud auth application-default login
```

Then verify:

```bash
source gcp/project.env
bash scripts/preflight_gcp.sh
```

## Required APIs

The deploy script enables:

- `run.googleapis.com`
- `artifactregistry.googleapis.com`
- `cloudbuild.googleapis.com`
- `aiplatform.googleapis.com`
- `storage.googleapis.com`
- `bigquery.googleapis.com`

## Permissions Needed

For a hackathon deployment, the active account should be able to:

- enable services on the project,
- create Artifact Registry repositories,
- run Cloud Build,
- deploy Cloud Run services and jobs,
- create and write to a Cloud Storage bucket,
- call Vertex AI Gemini,
- create or write BigQuery tables if we enable BigQuery export.

Owner or Editor will work for a short-lived hackathon project. A tighter setup would use:

- Service Usage Admin
- Artifact Registry Admin
- Cloud Build Editor
- Cloud Run Admin
- Storage Admin
- Vertex AI User
- BigQuery Admin
- Service Account User

## Deploy

```bash
source gcp/project.env
bash scripts/deploy_gcp.sh
gcloud run jobs execute scaffold-audit-job --region "$REGION" --wait
```

The review UI deploys as `scaffold-review`. By default it is public for demo convenience. Use:

```bash
export ALLOW_UNAUTHENTICATED=false
```

before deploy to put it behind IAM.

