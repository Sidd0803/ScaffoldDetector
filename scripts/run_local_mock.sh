#!/usr/bin/env bash
set -euo pipefail

export DETECTOR_MODE="${DETECTOR_MODE:-mock}"
export MAX_CAMERAS="${MAX_CAMERAS:-50}"
python3 -m scaffold_audit.pipeline --limit "${1:-50}"

