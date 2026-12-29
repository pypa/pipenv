# Performance experiments, protocol 1

The reference fixture is the tracked benchmarks/Pipfile and requirements.txt
at a42928b23. Their SHA-256 digests are
1b06593dbf1f00c462d12bd4ee14eb6dd9c3fba34ce267888941cb98fb3ce561
and 6499d3375cc2aca6210fba117f5de87edd17fd9b9a2cadf904026e19189870f8.
Historical results use Linux Python 3.11.18. Pin one executable per arm and
record its version, git revision, uncommitted content digest, runner, tool
versions, fixture digest, requested backend and observed backend. Keep
absolute paths and locks private.

## Interfaces for the experiment driver

Use Python 3.11 standard library modules. Run from the repository root.
Store version 1 records in private per-trial directories. No tracing by default.

* pipenv.utils.benchmark_events.span(phase, **fields) is a context manager.
  Enable with PIPENV_BENCH_DIR (an existing private directory) and
  PIPENV_BENCH_TRIAL (an opaque hex ID). Write per-process JSONL records
  containing version, trial, pid, span, parent (nullable), phase, start_ns,
  end_ns, status (ok/error), child_user_s and child_system_s (nullable).
  Use monotonic_ns on the same host. Phases include environment, import,
  lock, resolve, write, prefetch, download, pip and sync. Optional allowlisted
  fields include backend, reason, bytes, count, digest. Drop unsafe data.
* benchmarks.performance.report.summarize_spans(events) groups by trial,
  unions wall intervals and preserves CPU coverage. paired_stats(rows)
  takes one row per arm with pair, arm (base/candidate), elapsed_s, valid,
  reason and optional workload identity. Keep invalid samples separate.
  For complete pairs report median, nearest-rank p90, deltas and percent
  change of medians. A zero baseline has no ratio. Repeat slowdowns over 5%.
* sandbox.Sandbox(root, fixture, backend) takes absolute Path objects for
  a new private trial root and a fixture directory. Expose project (Path),
  env (dict), reset(operation) and cleanup(). Use the benchmark row names.
  Prime warm cases in the same sandbox. Restore caller-provided seeds
  before timing. Never follow external cleanup targets.
* replay.capture/replay server contexts serve a Simple API under one stable
  loopback endpoint. Keep raw blobs private keyed by SHA-256. Verify all
  fixtures and hashes on replay. Log sanitized request IDs, bytes, retries,
  cache status and artifact digest. No network fallback. See replay.py for
  the concrete server interface.
* observe.py joins controlled pip diagnostics and request logs with verified
  installed inventory. A package record has category, name, version, marker,
  source ID, allowed hashes, selected artifact (filename, hash, tags), build
  count and duration. Unknown values are null. No raw URLs, paths or logs.
* run.py exposes capture, smoke, compare, profile and paired via
  python -m benchmarks.performance.run. Use --root for private scratch,
  --output-manifest for capture and --manifest to load frozen inputs.
  Version 1 run.json binds snapshot ID, blob and seed digests, fixtures,
  endpoint, control identity and cache recipes. Reject drift. Compare accepts
  --experiments A,B or C or D and --pairs 10. C and D require --locks.
  Profile E separately with optional --arm. Paired trials take --base,
  --candidate, --pairs and --mode replay or live.

## Measurement rules

Alternate the order of arms. Reset project, lock, virtualenv and tool caches
per operation. Time fresh import directly. Prime warm trials outside timing.
Record failures and rerun whole invalid pairs. Require equivalent inventories,
dependency checks and sources before claiming improvement. Keep detailed
traces, profiles and optional process-tree memory sampling outside timing.
Run replay in a disposable environment with egress denied except loopback.
Never publish raw fixture snapshots or unfiltered subprocess output.
