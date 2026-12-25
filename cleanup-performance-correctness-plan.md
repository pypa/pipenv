# Plan: Pipenv correctness, performance and code cleanup

**Generated**: 2026-12-25
**Mode**: Local execution record

## Overview

Implement the [PRD](docs/dev/cleanup-performance-correctness-prd.md) in six independently reviewable changes. Protect locks first, correct graph and update results, then optimize measured costs. The PTY inventory is advisory. The execution logs below track local commits. The separate vendoring repair on main is included in the integration base.

## Integrated measurements

Linux x86_64, Python 3.11.14. The reference was `23353e415` and the integrated
revision was `b9f68f02d`. Timings are local medians. The download benchmark
measures Python allocations for generated responses, excluding network and
operating system buffers.

| Workload | Reference | Integrated |
| --- | ---: | ---: |
| Graph construction, 137 distributions | 53.225 ms | 24.691 ms |
| Metadata reads per graph | 413 | 137 |
| Parent lookup, 28 nodes | 333.404 ms | 0.256 ms |
| Incorrect parent sets, 28 nodes | 24 | 0 |
| Parent lookup, 56 nodes | Unmeasured | 0.574 ms |
| 128 MiB download, one worker | 128.023 MiB | 0.133 MiB |
| 128 MiB downloads, two workers | 256.046 MiB | 0.203 MiB |
| CLI `--where` | 160.4 ms | 124.6 ms |
| CLI `--help` | 45.8 ms | 47.7 ms |
| CLI `--version` | 16.1 ms | 16.0 ms |

Graph output matched the corrected T8 snapshot byte for byte. The reference
missed the upper bound in the combined update check. With both active constraints
on `Foo.Bar` and `foo_bar`, the integrated worker warned for versions 0 and 4
and accepted version 2.

## Assumptions

- Use `23353e415` after #7011 as the reference. Check for drift against the execution base before work starts. PR numbers below refer to the PRD’s delivery groups.
- Use up to three workers plus a local coordinator. Time targets are proposed review criteria. Repeat missed measurements before deciding whether to keep a change.
- No new dependencies, vendor edits, lock format changes or resolver replacement. Keep pip internals out of `pipenv/resolver/`.

## Prerequisites

- Read `AGENTS.md`, `CONTRIBUTING.md`, the PRD, affected files and recent history. Use the repository development environment, Git, Python 3.11+, pytest, Ruff, Black and pre-commit. Commands assume Bash at the repository root.
- Ensure each worker receives the PRD and this plan, including when they are untracked. Use separate task branches and worktrees. Run tests with the checkout first on the import path and verify `python -c 'import pipenv; print(pipenv.__file__)'`.
- Use local index fixtures. Initialize `tests/pypi` and only the additional test submodules required by selected integration cases. Record unavailable fixtures and native platforms. No production credentials are needed.

## Dependency Graph

```text
T1 → T2 → T7
T1 → T3 → T6 → T8 → T10
T1 → T4
T1 → T5
T4 + T8 → T9 → T11
T5 + T7 + T10 + T11 → T12
```

The task dependency lists are authoritative. T9 joins T4 and T8. T12 joins all four terminal branches.

## Tasks

### T1: Capture the baseline
- **depends_on**: []
- **agent_type**: local
- **ownership**: `benchmarks/dependency_graph.py` (new, measurement only)
- **description**: Record the baseline SHA, Python, platform, installed name/version list, fixture revisions, CLI medians and current check failures. Write a repeatable harness using actual metadata paths and the PRD’s two-node layers. Time construction separately from parent lookup. Report metrics to the coordinator. Include CLI startup, installed metadata reads and a direct-parent fixture in the report. Save benchmark inputs and outputs outside the checkout for later workers.
- **acceptance_criteria**:
  - Warm up once, then report seven-run medians. Default to 18, 24 and 28 nodes. Provide `--optimized` for the 56-node comparison after T8 only. Capture output snapshots for acyclic fixtures and the known defects.
- **validation**:
  - `PYTHONPATH="$PWD" python benchmarks/startup.py`
  - `PYTHONPATH="$PWD" python benchmarks/dependency_graph.py`
  - `git submodule status`
- **status**: Completed
- **log**: d345003cf. Measurement-only task verified by runtime snapshots on 23353e415, Linux x86_64 Python 3.11.14. Graph 53.225 ms, 413 metadata reads across 137 distributions. 28-node parent query 333.404 ms, 24 wrong. CLI version/help/where 16.1/45.8/160.4 ms. Baseline Ruff 42, Black 161, hooks passed. Inputs, fixture SHAs and outputs in /tmp/pipenv-wave.
- **files edited/created**: benchmarks/dependency_graph.py

### T2: Fail safely when an artifact cannot be hashed · C1 · PR 1
- **depends_on**: [T1]
- **agent_type**: worker
- **ownership**: `pipenv/project.py`, `pipenv/routines/lock.py` (only if failure propagation requires it), `pipenv/utils/{resolver,sources,fileutils}.py`, `tests/unit/{test_sources,test_resolver_regressions}.py`, `tests/integration/test_hash_failures.py` (new), `news/hash-download.bugfix.rst`
- **description**: Consolidate the duplicate prefix and file digest helpers. Trace fallback from index responses through `collect_hashes` and its thread pool to lock writing. Remove the redundant encode/decode and clarify the reader’s lack of caching. Handle suppressed errors and partial results explicitly.
- **acceptance_criteria**:
  - Test 404, timeout, interrupted reads, a subsequent success, local files and supplied hashes. Exhausted fallback fails with the artifact and cause, without secrets or AttributeError. No partial hash set is accepted. Existing Pipfile.lock and pylock.toml stay byte-identical on failure. Cover new projects too. Include one successful artifact followed by a failed sibling for the same release, plus a valid alternate hash source.
- **validation**:
  - `python -m pytest -q tests/unit/test_sources.py tests/unit/test_resolver_regressions.py tests/integration/test_hash_failures.py`
  - `python -m pytest -q tests/integration/test_lock.py::test_lock_includes_hashes_for_all_platforms`
  - `python -m pytest -q tests/unit/test_locking_no_mutation.py tests/unit/test_pylock_artifacts.py`
- **status**: Completed
- **log**: 9fcc69d01. Five unit and two CLI failures reproduced. Fixed the local index directory fallback during validation. 79 targeted and 2996 unit tests passed, 14 skipped. Verified unchanged existing locks and absent new locks on failure.
- **files edited/created**: news/hash-download.bugfix.rst, pipenv/project.py, pipenv/utils/fileutils.py, pipenv/utils/resolver.py, pipenv/utils/sources.py, tests/integration/test_hash_failures.py, tests/unit/test_resolver_regressions.py, tests/unit/test_sources.py

### T3: Render disconnected cycles · C2 · PR 2
- **depends_on**: [T1]
- **agent_type**: worker
- **ownership**: `pipenv/utils/dependency_tree/__init__.py`, `tests/unit/test_dependency_tree.py`, `tests/integration/test_graph_cycles.py` (new), `news/graph-cycles.bugfix.rst`
- **description**: Separate display entry selection from structural roots used in `reverse()`. Select one deterministic representative of each uncovered source cycle in each direction. Track ancestors per path so shared descendants remain visible.
- **acceptance_criteria**:
  - A↔B plus C, self-loops, linked cycles, a rooted cycle and a diamond terminate with stable coverage. Keep ordinary acyclic output, indentation, JSON fields and direct reverse constraints intact. Exercise forward and reverse ASCII, Unicode and JSON trees plus flat JSON. Shuffle discovery order and assert the smallest canonical name represents each uncovered source cycle.
- **validation**:
  - `python -m pytest -q tests/unit/test_dependency_tree.py tests/unit/test_graph_*.py tests/integration/test_graph_cycles.py`
  - `python -m pytest -q tests/integration/test_cli.py -k graph`
- **status**: Completed
- **log**: 57933b721. Four expected failures before correction. 21 graph cases and two CLI cases passed, plus all 512 directed three-node graphs both ways. Unit suite 2993 passed, 14 skipped. Hooks passed.
- **files edited/created**: news/graph-cycles.bugfix.rst, pipenv/utils/dependency_tree/__init__.py, tests/integration/test_graph_cycles.py, tests/unit/test_dependency_tree.py

### T4: Canonicalize update lookups · C6 · PR 4
- **depends_on**: [T1]
- **agent_type**: worker
- **ownership**: `pipenv/routines/update.py`, `tests/unit/test_update.py`, `tests/integration/test_update.py`, `news/update-names.bugfix.rst`
- **description**: Match parsed distribution names to the canonical keys returned by the graph worker. Check exact pins, conflict lookup and dependent selection without rewriting arbitrary command arguments.
- **acceptance_criteria**:
  - Foo.Bar, foo_bar and foo--bar resolve to the same warning for version 4 with a <3 parent. Version 2 stays quiet. Preserve URL, VCS, range and editable handling. Warnings remain advisory.
- **validation**:
  - `python -m pytest -q tests/unit/test_update.py tests/integration/test_update.py`
- **status**: Completed
- **log**: e9ce717a4. Reproduced missed warnings, missing parents and stale dotted-name pins. 74 focused tests passed including both resolvers. Unit suite 2999 passed, 14 skipped. Hooks passed.
- **files edited/created**: news/update-names.bugfix.rst, pipenv/routines/update.py, tests/integration/test_update.py, tests/unit/test_update.py

### T5: Inventory the remaining PTY dependency · follow-up
- **depends_on**: [T1]
- **agent_type**: explorer
- **ownership**: read-only
- **description**: Report to the coordinator which calls still need pexpect or ptyprocess. Compare native Bash handover and compatibility mode. This investigation is outside the six delivery PRs.
- **acceptance_criteria**:
  - Return a support matrix covering non-Bash shells, arguments, missing /dev/fd, resizing, suspend/resume, exit codes, cleanup and platform coverage. Identify missing tests and recommend retain or investigate. No dependency removal.
- **validation**:
  - `rg -n 'pexpect|ptyprocess|fork_compat|/dev/fd|SIGWINCH|SIGTSTP|SIGCONT' pipenv/shells.py pipenv/routines/shell.py pipenv/vendor/vendor.txt`
  - `python -m pytest -q tests/unit/test_shells.py tests/unit/test_shell.py`
- **status**: Completed
- **log**: Read-only inventory, source checks and 16 shell plus 4 Bash/compatibility tests passed on Linux. Retain both dependencies. See the terminal support matrix below.
- **files edited/created**: Plan report only, no source edits.

### T6: Preserve simultaneous extra constraints · C3 · PR 2
- **depends_on**: [T3]
- **agent_type**: worker
- **ownership**: `pipenv/utils/dependency_tree/__init__.py`, `tests/unit/test_dependency_tree.py`, `tests/integration/test_graph_extras.py` (new), `news/graph-extras.bugfix.rst`
- **description**: Replace target-only deduplication with semantics that retain distinct active requirements and nested extra requests. Keep expansion bounded for recursive extras. Exercise the worker’s dependents result through the existing update conflict check.
- **acceptance_criteria**:
  - For App → Lib[foo], separately declared dep>=1 and dep<3 both apply in either order. Version 4 warns and 2 passes. Unrelated parents do not acquire foo. Test exact duplicates, inactive markers, missing distributions and multiple requesting parents.
- **validation**:
  - `python -m pytest -q tests/unit/test_dependency_tree.py tests/unit/test_update.py tests/integration/test_graph_extras.py`
- **status**: Completed
- **log**: 27c5e3f61. Four failures reproduced for lost bounds and distinct nested extras. 63 targeted and 2995 unit tests passed, 14 skipped. Hooks passed.
- **files edited/created**: news/graph-extras.bugfix.rst, pipenv/utils/dependency_tree/__init__.py, tests/integration/test_graph_extras.py, tests/unit/test_dependency_tree.py

### T7: Bound memory during hashing · PR 5
- **depends_on**: [T2]
- **agent_type**: worker
- **ownership**: `pipenv/utils/{fileutils,sources,resolver}.py`, `tests/unit/test_hash_streaming.py` (new), `tests/integration/test_hash_failures.py`, `benchmarks/hash_streaming.py` (new)
- **description**: Use a bounded reader for hash-only downloads, keeping seekable callers working. Build a local chunk generator and measure peak traced allocation on the PR 1 version and the candidate using the same harness. Do not cache mutable URLs.
- **acceptance_criteria**:
  - Going from 32 to 128 MiB adds less than 2 MiB per worker. Compare reference digests and read sizes. Verify cleanup after success, timeout, truncation and concurrent locking. Record requests and peak memory separately for one and multiple workers.
- **validation**:
  - `python -m pytest -q tests/unit/test_hash_streaming.py tests/unit/test_sources.py tests/unit/test_resolver_regressions.py tests/integration/test_hash_failures.py`
  - `PYTHONPATH="$PWD" python benchmarks/hash_streaming.py`
- **status**: Completed
- **log**: 11f6cfd1c. Bounded-read regression failed before streaming and passed after. 69 focused and 3001 unit tests passed, 14 skips. 64 KiB reads, 0.133 MiB single-worker peak at 32 and 128 MiB. Two concurrent 128 MiB artifacts peaked at 0.203 MiB vs 256.046 MiB. Generated-response tracemalloc benchmark excludes transport.
- **files edited/created**: benchmarks/hash_streaming.py, pipenv/utils/fileutils.py, pipenv/utils/sources.py, tests/integration/test_hash_failures.py, tests/unit/test_hash_streaming.py, tests/unit/test_sources.py

### T8: Derive direct parents from graph edges · C4 · PR 2
- **depends_on**: [T6]
- **agent_type**: worker
- **ownership**: `pipenv/environment.py`, `pipenv/utils/dependency_tree/__init__.py`, `tests/unit/test_dependency_tree.py`, `tests/unit/test_outdated.py`, `tests/integration/test_outdated_parents.py` (new), `news/graph-parents.bugfix.rst`
- **description**: Build the direct reverse index without materializing nested output. Preserve constraints on each incoming edge and keep update’s transitive query separate. Check callers before removing obsolete recursive helpers.
- **acceptance_criteria**:
  - In A → B → C<3, C reports B and <3. Update still sees A transitively. Multiple parents, cycles, extras and isolated packages retain their meanings. Add an edge-count assertion and ensure the direct query never calls nested rendering. Exercise the graph worker and the outdated CLI on the same installed chain. Assert the direct parent through the environment API and verify the CLI reports the direct constraint where applicable. Hand T10 corrected PR 2 outputs for all renderers and dependents alongside fixture inputs and the baseline timing.
- **validation**:
  - `python -m pytest -q tests/unit/test_dependency_tree.py tests/unit/test_outdated.py tests/unit/test_update.py`
  - `PYTHONPATH="$PWD" python benchmarks/dependency_graph.py --optimized`
  - `python -m pytest -q tests/integration/test_outdated_parents.py`
- **status**: Completed
- **log**: 2d85a52d0. Four failures turned green. 72 unit and one integration case passed, full unit 2998 passed, 14 skipped. All direct parents correct. Medians for 28 and 56 packages were 0.250 and 0.526 ms. Corrected snapshot graph-T8.json saved.
- **files edited/created**: news/graph-parents.bugfix.rst, pipenv/environment.py, pipenv/utils/dependency_tree/__init__.py, tests/integration/test_outdated_parents.py, tests/unit/test_dependency_tree.py, tests/unit/test_outdated.py

### T9: Propagate prerelease policy · C5 · PR 4
- **depends_on**: [T4, T8]
- **agent_type**: worker
- **ownership**: `pipenv/routines/outdated.py`, `pipenv/environment.py`, `tests/unit/test_outdated.py`, `tests/integration/test_cli.py`, `news/outdated-pre.bugfix.rst`
- **description**: Follow the policy from `do_outdated` through `get_outdated_packages`, `get_package_info`, `get_finder` and the candidate filter. Respect project and per-package settings. Remove the empty wheel/source branch. Recheck C6 against PR 2.
- **acceptance_criteria**:
  - With installed 1.0 and candidate 2.0rc1, both --outdated and --dry-run honor --pre. Cover default policy, project opt-in, a stable alternative and no matching candidates. Verify both commands leave project files and installed versions unchanged. Strengthen `test_pipenv_outdated_prerelease` to assert candidate selection or reported versions beyond the return code.
- **validation**:
  - `python -m pytest -q tests/unit/test_outdated.py tests/unit/test_update.py tests/integration/test_update.py`
  - `python -m pytest -q tests/integration/test_cli.py -k outdated`
- **status**: Completed
- **log**: 736003590. Both resolver CLI cases failed initially. 93 focused checks plus three CLI tests passed, 3018 unit tests passed, 14 skipped. Verified stable and prerelease choices and unchanged Pipfile, lock and installed versions with both --outdated and --dry-run.
- **files edited/created**: news/outdated-pre.bugfix.rst, pipenv/environment.py, pipenv/routines/outdated.py, tests/integration/test_cli.py, tests/unit/test_outdated.py

### T10: Reuse metadata within a graph build · PR 3
- **depends_on**: [T8]
- **agent_type**: worker
- **ownership**: `pipenv/utils/dependency_tree/__init__.py`, `tests/unit/test_dependency_tree.py`, `benchmarks/dependency_graph.py`
- **description**: Reuse parsed metadata per distribution within one build. Preserve egg-info requires.txt fallback, first-distribution precedence and behavior for missing fields. Compare with corrected PR 2 snapshots. Measure repeated environment scans. Record potential cross-command reuse as follow-up if it would require changing T9-owned code.
- **acceptance_criteria**:
  - Target at least 30% lower construction median on the same installed set. Verify identical flat, nested, reverse, text and dependent output on corrected fixtures. A second build sees changed metadata. Doubling 28 to 56 nodes takes under 4× for direct parents.
- **validation**:
  - `python -m pytest -q tests/unit/test_dependency_tree.py tests/unit/test_graph_*.py tests/integration/test_graph_*.py`
  - `PYTHONPATH="$PWD" python benchmarks/dependency_graph.py --optimized`
- **status**: Completed
- **log**: f5be85ea2. Regression measured four metadata reads instead of one. 29 targeted checks passed and 3,000 unit tests passed, 14 skipped. Python 3.12–3.15 metadata checks passed. T8 to T10 graph median 54.998 to 25.232 ms, 413 to 137 reads. Snapshots identical. Parent lookup 0.257/0.572 ms at 28/56 nodes. Three installed-package scans in outdated remain separate pending follow-up.
- **files edited/created**: pipenv/utils/dependency_tree/__init__.py, tests/unit/test_dependency_tree.py

### T11: Defer startup imports · PR 6
- **depends_on**: [T9]
- **agent_type**: worker
- **ownership**: `pipenv/cli/{__init__,command,options}.py`, `pipenv/environment.py`, `pipenv/utils/virtualenv.py`, `tests/unit/test_cli_startup.py`, `tests/integration/test_cli.py`
- **description**: Profile --where and defer heavy imports only where profiling supports it. Preserve CLI dispatch, warning filters, project setup and completion. Keep type-only imports available to static checks.
- **acceptance_criteria**:
  - Target 20% faster --where. Investigate repeatable regressions above 10% for --help or --version. Check stdout, stderr and status with nested directories, long paths, PIPENV_PIPFILE, no project, dotenv, both completion paths and virtualenv notices.
- **validation**:
  - `python -X importtime -m pipenv --where`
  - `PYTHONPATH="$PWD" python benchmarks/startup.py`
  - `python -m pytest -q tests/unit/test_cli_startup.py tests/integration/test_cli.py`
- **status**: Completed
- **log**: 0203bb6d7. The --where test detected pip requirement imports before the change. Deferred imports in Project, Environment, dependencies and Sources after profiling. 28 CLI checks and 3019 unit tests passed, 4 and 14 skipped respectively. --where median 181.5 to 122.2 ms, repeat 124.5 ms. Eight subprocess comparisons matched, including nested long paths, missing projects, explicit and invalid Pipfiles, dotenv, virtualenv warnings and both completion paths. Normalized traceback paths and line numbers.
- **files edited/created**: pipenv/environment.py, pipenv/project.py, pipenv/utils/dependencies.py, pipenv/utils/sources.py, tests/unit/test_cli_startup.py

### T12: Integrate and validate the six PRs
- **depends_on**: [T5, T7, T10, T11]
- **agent_type**: local
- **ownership**: Integration workspace only. Reconcile listed task files, `pipenv/environment.py`, `pipenv/routines/outdated.py`, `tests/unit/test_outdated.py` and `tests/integration/test_update.py`. Coordinator alone updates this plan.
- **description**: Combine reviewed patches in dependency order. Reconcile metadata reuse with the prerelease path and startup imports. Keep optional cross-consumer snapshot changes out of integration. Verify the combined C3/C6 warning using a dotted name and multiple active constraints. Record the PTY report separately.
- **acceptance_criteria**:
  - All six regressions pass at the CLI or worker boundary and each behavior change has a news fragment. Record paired benchmarks, baseline deltas and platform gaps. No new lint failures, lock mutation on failure or unrelated vendor changes. Follow the full testing strategy below.
- **validation**:
  - `python -m pytest tests/unit -x`
  - `python -m pytest -q tests/integration/test_{hash_failures,lock,pylock,update,cli,outdated_parents}.py tests/integration/test_graph_*.py`
  - `PYTHONPATH="$PWD" python benchmarks/dependency_graph.py --optimized`
  - `PYTHONPATH="$PWD" python benchmarks/hash_streaming.py`
  - `PYTHONPATH="$PWD" python benchmarks/startup.py`
  - `git diff --check`
- **status**: Completed
- **log**: Merged T7, T10 and T11 at 516b22bc9, 024bc9f36 and b9f68f02d. The combined suite passed 107 integration tests, skipping three safety tests and a shared cache clear. Review found pip-specific connection exceptions bypassed the artifact error handler. Two failing tests passed after PR 5 follow-up a6c495235, integrated in 0cade0bd4. A real connection refusal named the failed wheel and created neither lock. Reran all 61 hash, lock and pylock integration cases successfully. Final unit suite with the project virtualenv active passed 3037 tests including the live resolver, skipping 13 Windows-only cases. Pre-commit and diff checks passed. Standalone Ruff and Black matched the reference findings (42 diagnostics and 161 files). No vendor changes. Native macOS and Windows cleanup tests remain unverified.
- **files edited/created**: cleanup-performance-correctness-plan.md, pipenv/utils/sources.py, tests/unit/test_sources.py (PR 5 follow-up)

## Parallel Execution Groups

| Wave | Tasks | Can Start When |
| --- | --- | --- |
| 1 | T1 | Reference checkout and fixtures identified |
| 2 | T2, T3, T4 | T1 evidence available |
| 3 | T5, T6, T7 | T1, T3 and T2 respectively complete |
| 4 | T8 | T6 complete |
| 5 | T9, T10 | T8 complete and T4 available for T9 |
| 6 | T11 | T9 complete |
| 7 | T12 | T5, T7, T10 and T11 reports available |

These are capacity-aware launch groups. Start eligible tasks early when a slot opens. Run benchmarks without competing test or benchmark jobs.

## Integration Strategy

- Workers are not alone. Edit only owned files directly in your workspace. Never overwrite unrelated changes or use another worker’s worktree. Return changed paths, a patch including new files, base revision, test evidence, blockers and outstanding risks. The parallel-task execution uses local commits and local integration merges. No cleanup changes are published.
- The coordinator applies prerequisite patches in fresh worktrees before launching dependent tasks. Group T2 as PR 1, T3/T6/T8 as PR 2, T10 as PR 3, T4/T9 as PR 4, T7 as PR 5 and T11 as PR 6. T1 supplies the graph harness to PR 3 and to prior measurement runs as a temporary overlay. T7 supplies its own harness to both revisions.
- Serialize changes in `environment.py` through T8 → T9 → T11. T9 and T10 use separate worktrees with T8 applied. Integrate their results locally before the combined run. Keep performance changes separable from correctness fixes. Attribute any T12 reconciliation to its owning PR and rerun affected tests.
- On blockage, report the failed command, evidence and required input. Pause descendants only, continue independent tasks and return ownership conflicts to the coordinator. A missing PTY platform is a recorded finding. An unresolved lock integrity defect blocks the affected change.

## Testing Strategy

- For C1–C6, run each new regression against the original behavior and the fix. Keep baseline failures in the handoff. Run local-index cases with both pip and pure-Python resolvers when they share the path. Exercise supported platform CI for shell and path behavior.
- Repeat measurements using the PRD protocol on the same host. Use deterministic output, allocation bounds and work counts for regression tests. Keep wall-clock comparisons out of CI gates.
- T1 and T12 both run `ruff check pipenv/ tests/`, `black --check .` and `pre-commit run --all-files`. Compare exact findings with the baseline and inspect new files separately. Run T12’s suites on the integrated tree. Report skips and failures explicitly. Recheck every proposed PR in isolation against its prerequisites.

## Risks and Mitigations

- **Lock integrity.** Never accept a partial digest after a transport error. Check existing lock bytes and missing-file cases before and after failure.
- **Graph semantics.** Separate display roots from structural roots and direct constraints from transitive reachability. Compare C2–C4 fixtures after each graph change.
- **Misleading performance wins.** Compare the same outputs on the same distributions and keep cache lifetime local. Revert a regressing optimization independently of its regression tests.
- **Shared files.** The coordinator owns integration, plan status and any scope reassignment. Workers report blockers instead of broadening edits.

## Reviewer Notes

- Independent plan review confirmed the dependency ordering and same-wave ownership. Revised T8 to produce corrected snapshots for T10 and to exercise C4 through the worker and CLI. Pinned benchmark imports to the checkout, added mixed artifact failures and shuffled cycle ordering, and excluded new optimizations from final integration.
- Local review found that the existing prerelease CLI test checks only the exit code. T9 now requires evidence of the selected version.

## T5 terminal support matrix

| Scenario | Current behavior | Coverage required before removal |
| --- | --- | --- |
| POSIX Bash without arguments and usable `/dev/fd` | Bash owns the terminal and exit status. The startup file closes its descriptor and activates after bashrc. | Verify prompt, echo and descriptor cleanup on Linux and macOS. |
| Other POSIX compatibility shells, Bash arguments or unavailable `/dev/fd` | pexpect and ptyprocess relay activation, arguments, deactivation, resizing and stop/resume signals. | Exercise real non-Bash terminals, inaccessible descriptors, resize, suspend, resume, signal exits and failure cleanup. |
| Windows, fancy mode, pwsh environment selection or POSH_THEME | Bypasses the compatibility relay. Windows returns the subprocess status and POSIX hands over with exec. | Check Windows activation, quoting and status on a native runner. |

Retain both dependencies. In the relay, child close lacks a surrounding finally
and a signal exit may leave exitstatus unset. Investigate those cases separately.
