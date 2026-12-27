Retry transient Git connection failures during package name discovery in CI
using the existing ``PIPENV_MAX_RETRIES`` limit (observed on PR #6894).
Ignore a virtualenv that disappears while Pipenv scans sibling environments on Windows.
