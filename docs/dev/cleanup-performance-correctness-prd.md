---
orphan: true
---

# Pipenv correctness, performance and code cleanup

| Field | Value |
| --- | --- |
| Status | Draft for maintainer review |
| Date | 2026-12-25 |
| Baseline | `23353e415` on `main`, after #7011 |
| Affected commands | `lock`, `graph`, `update`, `upgrade`, `--where` |
| Delivery | Six proposed pull requests and one follow-up investigation |

## 1. Decision requested

Prioritize reliable locks and accurate dependency reports before further vendor removal.
Start with the artifact download failure and the missing graph constraints.
Both can mislead users acting on a failed lock or a proposed upgrade.
Use the corrected graph as the reference for performance work.

The proposed release criteria are that all six reproduced defects have regression tests,
failed artifact downloads cannot produce incomplete locks, and graph queries avoid
repeated metadata parsing and unnecessary expansion of shared dependencies.
The timing targets below are proposals for review.

## 2. User outcomes and regression cases

The following cases were reproduced locally with synthetic distributions or mocked
responses. They exercise the affected functions. Each delivery PR should also test
the command that exposes the behavior.

| ID | Reproduction and current behavior | Required result |
| --- | --- | --- |
| C1 | Return HTTP 404 for an artifact when the resolver falls back to downloading its hash. `HashCacheMixin.get_hash` calls `.encode()` on `None`. | If no trusted hash can be obtained, fail with the artifact name and cause. Preserve existing lockfiles and omit credentials from diagnostics. |
| C2 | Install A requiring B and B requiring A, alongside unrelated C. Flat JSON lists all three. Text and JSON tree show only C. | Forward and reverse trees include the disconnected cycle and C. Traversal terminates and repeated runs give the same output. |
| C3 | App requests Lib[foo]. Lib declares both `dep>=1` and `dep<3` for foo. Only the first constraint survives. | Both constraints apply. Pinning dep to 4 warns about Lib, while pinning to 2 does not. Reversing declaration order gives the same result. |
| C4 | In A → B → C, `Environment.reverse_dependencies()` reports A as C’s parent, losing B. | Preserve B as the direct parent and its constraint. Consumers that need transitive dependents can also find A. |
| C5 | Offer only 2.0rc1 above installed 1.0. Calling `get_outdated_packages(pre=True)` with default project settings filters out the candidate. | `update --outdated --pre` and `update --dry-run --pre` honor the flag during both candidate discovery and resolution. Preserve the default stable-release policy. |
| C6 | Request `Foo.Bar==4` when a parent requires `foo-bar<3`. The conflict lookup misses the canonical dependency key. | Dots, underscores, case and repeated separators give equivalent results for distribution names. Preserve URL and VCS arguments verbatim. |

### Compatibility decisions

- Keep the existing CLI flags and JSON field names. Maintain the order and shape
  of ordinary acyclic trees. Preserve distinct incoming constraints on shared children.
- For C2, prefer one deterministic entry per otherwise unreachable source cycle,
  using the lexicographically smallest canonical name in that cycle.
  Stop at an ancestor already on the current path. Include a self-dependent package
  once. A cycle already reachable from a normal root needs no additional root.
- For C3 and C6, retain the existing advisory role of conflict warnings.
  The resolver still decides whether an upgrade succeeds. Inactive extras must
  contribute no constraints.
- For C1, retain valid index-provided hashes and existing fallback opportunities.
  Never silently accept a partially read artifact or write a lock missing required hashes.
  Successful runs should retain the same digest values, ordering and lock formats.

## 3. Performance baseline and proposed targets

Measurements came from Linux with Python 3.11.14 on the baseline revision.
They describe local workloads. Compare revisions on the same machine with the
same interpreter, package set and cache state. Record results in each PR.

| Workload | Observed baseline | Proposed acceptance criterion |
| --- | --- | --- |
| Build a graph of 137 installed distributions with explicit extras enabled | 52.7 ms median. A per-distribution metadata cache prototype took 23.1 ms with identical flat JSON. | Reduce median graph construction time by at least 30%. Verify flat, nested, reverse and dependent output. |
| Compute reverse dependencies for shared subgraphs | 18 packages took 2.95 ms, 24 took 45 ms and 28 took 326 ms in individual runs. | Compute direct parents by visiting each edge once. Never materialize a nested tree for this query. Doubling the fixture from 28 to 56 packages should take less than 4× the median time. |
| Hash a 32 MiB mocked download | Peak traced allocation was 32.7 MiB. Two identical calls caused two downloads. | Stream bytes with bounded buffers. Increasing a generated response from 32 to 128 MiB should add less than 2 MiB of peak traced allocation per worker. |
| Start the CLI in this checkout | Median `--where` 171.3 ms, `--help` 46.1 ms, `--version` 16.4 ms. | Aim for a 20% reduction in `--where` latency. Investigate any repeatable regression above 10% in help or version. |

### Measurement protocol

1. Run `python benchmarks/startup.py` on both revisions. The script warms each
   command once and reports the median of seven subprocess runs. Use
   `python -X importtime -m pipenv --where` to locate avoidable imports.
2. For graph construction, discover distribution paths once, then recreate the
   distribution objects for each run. Time `PackageDAG.from_pkgs` separately from
   rendering. Compare at least seven timed runs after warm-up and retain a snapshot
   of the package list. Check legacy egg metadata and missing fields separately.
3. For reverse dependencies, create two distributions per layer. Each depends on
   both distributions in the next layer. The last pair has no dependencies.
   Time `Environment.reverse_dependencies()` and verify every direct edge.
   Run the larger case only after removing path expansion. Use edge-visit counts
   for CI to avoid machine-dependent timing failures.
4. For hashing, use a local response generator and `tracemalloc`. Generate chunks
   on demand, compare against a known digest, and count reads and requests.
   Repeat with a truncated response and concurrent requests. Measure one worker
   separately from the resolver’s parallel workload.

## 4. Delivery sequence

| PR | Scope and implementation boundaries | Evidence required for review |
| --- | --- | --- |
| 1 | **Handle failed hash downloads (C1).** Consolidate duplicate file hashing and hash-prefix normalization in `pipenv/project.py` and `pipenv/utils/sources.py`. Remove the redundant encoding round trip in `pipenv/utils/resolver.py`. | Cover a 404, timeout, interrupted read, successful retry, local file and supplied digest. Verify unchanged lockfiles on failure, including pylock output where enabled. |
| 2 | **Restore graph correctness (C2–C4).** Keep edge constraints and activating extras in `pipenv/utils/dependency_tree/`. Derive direct parents from edges in `pipenv/environment.py`. | Compare text, Unicode, JSON, JSON tree and reverse output. Include rootless cycles, self-loops, shared children, multiple active constraints and an inactive extra. |
| 3 | **Reduce graph work.** Reuse parsed metadata within one graph build. Route outdated checks through the direct parent lookup from PR 2. Avoid a separate full installed-package scan for each consumer where practical. | Show paired graph benchmarks and output comparisons. Rebuilding after an install must see changed metadata. Retain legacy `requires.txt` support. |
| 4 | **Respect update options and names (C5–C6).** Propagate prerelease policy through `pipenv/routines/outdated.py` and `Environment.get_package_info`. Canonicalize distribution keys at lookup in `pipenv/routines/update.py`. | Test explicit flags, project policy, stable defaults, equivalent names and conflicting pins. Verify dry runs leave the project unchanged. |
| 5 | **Bound artifact memory.** Stream the hash-only path in `pipenv/utils/fileutils.py` or a dedicated reader. Preserve any callers that need a seekable buffer. | Provide allocation measurements, identical hashes, response cleanup on exceptions and a parallel locking test. |
| 6 | **Reduce CLI startup work.** Profile `pipenv/cli/`, `pipenv/environment.py` and `pipenv/utils/virtualenv.py`. Defer annotation-only imports and move command-specific dependencies close to use. | Report paired startup medians. Preserve nested-directory discovery, `PIPENV_PIPFILE`, missing-project errors, dotenv behavior, completion and virtualenv notices. |

PRs 3 and 5 depend on PRs 2 and 1 respectively. PR 4 can start independently,
with its conflict tests repeated after PR 2. Keep cleanup local to each change.
For example, remove the empty wheel/source conditional while changing candidate
selection in PR 4.

## 5. Alternatives and exclusions

- **Persistent artifact caching.** The current `HashCacheMixin` name implies
  reuse that the implementation does not provide. Prefer a clearly named reader
  until immutable identity, invalidation and concurrency rules are defined.
  A URL alone cannot establish that two responses contain the same bytes.
- **Global metadata caching.** Limit reuse to one graph build so changes in a
  virtualenv remain visible between commands.
- **Replacing the resolver or changing lock formats.** Neither is needed for
  these fixes. Keep pip internals out of `pipenv/resolver/`.
- **Removing pexpect and ptyprocess.** Treat this as a separate feasibility study.
  Inventory non-Bash shells, arguments, hosts without `/dev/fd`, terminal resizing,
  job control, exit status and cleanup. Require demonstrated parity before removal.
  This PRD proposes no vendor changes or new dependencies.

## 6. Verification and release

Each behavior change needs a failing regression test on the baseline and a passing
test on the proposed revision. Run the focused suites below as applicable, then
the full unit suite and repository checks from [Contributing](contributing.md).

```sh
python -m pytest tests/unit/test_sources.py tests/unit/test_resolver_regressions.py
python -m pytest tests/unit/test_dependency_tree.py tests/unit/test_graph_*.py tests/unit/test_update.py
python -m pytest tests/integration/test_lock.py tests/integration/test_update.py
python -m pytest tests/integration/test_cli.py
python -m pytest tests/unit -x
ruff check pipenv/ tests/
black --check .
pre-commit run --all-files
```

Use local index fixtures for download and prerelease scenarios. Exercise both
resolver backends where the affected behavior is shared. Record platform skips,
benchmark conditions and any pre-existing check failures. Add a news fragment
for each user-visible change and document intended output or exit-code changes
in the commit body.

Ship each PR independently after review. If an optimization regresses output,
revert that optimization while retaining its correctness tests and earlier fixes.
A lock integrity failure blocks release of the affected change.
