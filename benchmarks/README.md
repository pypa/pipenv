# Pipenv Package Manager Benchmark

This directory contains benchmarking tests for pipenv based on the [python-package-manager-shootout](https://github.com/lincolnloop/python-package-manager-shootout) project.

## Purpose

These benchmarks help validate that pipenv performance doesn't regress over time by testing common package management operations against a real-world dependency set from [Sentry's requirements](https://github.com/getsentry/sentry/blob/51281a6abd8ff4a93d2cebc04e1d5fc7aa9c4c11/requirements-base.txt).

## Operations Benchmarked

- **tooling** - Installing pipenv using the current development version
- **import** - A complete `pipenv install -r requirements.txt`, including
  environment creation, locking and installation
- **lock** - Generating Pipfile.lock from dependencies
- **install-cold** - Installing packages with empty cache
- **install-warm** - Installing packages with populated cache
- **update** - Updating all packages to latest versions
- **add-package** - Adding a new package and updating lock file

## Usage

### Local Testing

```bash
# Run all benchmark operations
make benchmark

# Clean benchmark artifacts
make benchmark-clean

# Run individual operations
cd benchmarks
python benchmark.py                    # Run full benchmark suite
python benchmark.py setup              # Reuse the checked-in requirements.txt
python benchmark.py tooling            # Benchmark pipenv installation
python benchmark.py import             # Benchmark requirements import
python benchmark.py lock-cold          # Benchmark lock with cold cache
python benchmark.py lock-warm          # Benchmark lock with warm cache
python benchmark.py install-cold       # Benchmark install with cold cache
python benchmark.py install-warm       # Benchmark install with warm cache
python benchmark.py update-cold        # Benchmark update with cold cache
python benchmark.py update-warm        # Benchmark update with warm cache
python benchmark.py add-package        # Benchmark adding a package
python benchmark.py stats              # Generate stats.csv

# Benchmark the experimental pure-Python resolver backend
python benchmark.py --backend pure-python

# Benchmark the uv resolver backend (requires uv on $PATH; cold runs
# also clear uv's cache)
python benchmark.py --backend uv

# Local diagnosis helpers
python benchmark.py lock-warm --repeat 3
python benchmark.py lock-warm --profile
python benchmark.py update-warm --output-json update-results.json
```

### CI Integration

The benchmarks run automatically in GitHub Actions on the `ubuntu-latest` runner as part of the CI pipeline, once per resolver backend (`pip`, `pure-python` and `uv`). The `pure-python` and `uv` jobs are non-blocking while those backends are experimental. Results are:

- Displayed in the job summary with timing statistics, one table per backend
- Uploaded as `pipenv-benchmark-stats-<backend>` artifacts for historical analysis
- Used to detect performance regressions

## Files

- `benchmark.py` - Main benchmark runner script
- `Pipfile` - Base Pipfile template (dependencies added during import)
- `requirements.txt` - Checked-in benchmark fixture generated from Sentry’s pinned requirements-base.txt
- `timings/` - Directory created during benchmarks to store timing data
- `stats.csv` - Generated CSV with benchmark results
- `benchmark-results.json` - Per-run command timings for local/CI comparison
- `performance-diagnostics.json` - Optional sanitized phase counts and timing
  spans from the CI benchmark. Enable locally with
  `PIPENV_BENCHMARK_DIAGNOSTICS=1`. Raw events stay under `timings/`.

## Dependencies

The benchmark uses Sentry's `requirements-base.txt` as a representative real-world dependency set. This includes packages like:

- Django and related packages
- Database connectors
- Serialization libraries
- HTTP clients
- Development tools

## Notes

- Benchmarks only run on Linux in CI to ensure consistent timing measurements
- System dependencies (libxmlsec1-dev, librdkafka-dev) are installed for Sentry requirements
- Cache clearing ensures cold/warm scenarios are properly tested
- `--backend` selects the resolver backend by writing `[pipenv] resolver_backend` into the benchmark `Pipfile`; the default `pip` backend leaves the key unset. Non-default backends are labelled in the `tool` column of `stats.csv` (e.g. `pipenv (pure-python)`) and in the `backend` field of `benchmark-results.json`
- `python benchmark.py` reuses an existing local `requirements.txt`; run `python benchmark.py setup --force-setup` to refresh the fixture from the pinned revision. Review the diff before committing. Setup also downloads the file if it is missing
- Results include elapsed time, CPU time, memory usage, and I/O statistics where the platform exposes them
- `--profile` writes `.prof` files under `timings/` and keeps pipenv resolver work in-process for easier local profiling
