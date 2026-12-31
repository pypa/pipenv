#!/usr/bin/env bash
# Run from the checkout being measured, using the same config for both revisions.
set -eu
config="$(cd "$(dirname "$0")" && pwd)/unit-coverage.ini"
report="$1"
mkdir -p "$report"
python -m pytest tests/unit -q --override-ini="addopts=-ra" \
  --junitxml="$report/junit.xml" --cov --cov-config="$config" \
  --cov-report="json:$report/coverage.json" --cov-report="html:$report/html"
