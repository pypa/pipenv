#!/usr/bin/env bash
# Run from the checkout being measured, using the same config for both revisions.
set -eu
config="$(cd "$(dirname "$0")" && pwd)/unit-coverage.ini"
PIPENV_COVERAGE_ROOT="$(pwd -P)"
# Start both revisions with an empty cache. A warm one would skip download code.
PIPENV_CACHE_DIR="$(mktemp -d)"
trap 'rm -rf "$PIPENV_CACHE_DIR"' EXIT
export PIPENV_COVERAGE_ROOT PIPENV_CACHE_DIR
report="$1"
mkdir -p "$report"
python -m pytest tests/unit -q --override-ini="addopts=-ra" \
  --junitxml="$report/junit.xml" --cov --cov-config="$config" \
  --cov-report="json:$report/coverage.json" --cov-report="html:$report/html"
