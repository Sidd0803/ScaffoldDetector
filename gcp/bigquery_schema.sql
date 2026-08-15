CREATE TABLE IF NOT EXISTS `PROJECT_ID.scaffold_audit.cases` (
  case_id STRING,
  run_id STRING,
  category STRING,
  priority STRING,
  review_status STRING,
  camera_id STRING,
  camera_name STRING,
  camera_area STRING,
  camera_latitude FLOAT64,
  camera_longitude FLOAT64,
  snapshot_uri STRING,
  detection_label STRING,
  detection_confidence FLOAT64,
  detection_box_2d STRING,
  nearest_permit_id STRING,
  nearest_permit_status_bucket STRING,
  nearest_permit_expiration_date DATE,
  nearest_permit_distance_m FLOAT64,
  nearest_permit_address STRING,
  rationale STRING,
  created_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS `PROJECT_ID.scaffold_audit.human_reviews` (
  case_id STRING,
  reviewer STRING,
  decision STRING,
  notes STRING,
  reviewed_at TIMESTAMP
);

