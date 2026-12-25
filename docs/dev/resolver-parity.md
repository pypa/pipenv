# Resolver parity runbook

Use the [parity corpus](resolver-parity-prd.md) to check the proposed
[default resolver change](https://github.com/pypa/pipenv/pull/6894).
Each case compares both backends against an independent expectation and
then against each other. Two identical locks can still fail.

## Replay a case

Prepare the [test environment](contributing.md) with Git, the test submodules,
an editable installation with the tests and dev extras, and cached build tools.
Activate it and check that `pipenv --support` points to the checkout under test.
After setup, the cases use local wheels, local Git repositories and loopback HTTP.
Allow loopback even when testing with external network access disabled.

Run these commands from the repository root in a POSIX shell.
Invoke the file directly because broad test discovery skips the dedicated suite.

```sh
python -m pytest tests/integration/test_resolver_parity.py -k backtracking -vv
python -m pytest tests/integration/test_resolver_parity.py -vv
PIPENV_PARITY_SUITE=extended python -m pytest tests/integration/test_resolver_parity.py -vv
```

The core run covers backtracking, unsatisfiable constraints, markers, extras
and private indexes. The extended run adds release policy, direct references,
artifact coverage, warm and cold repeats, and install checks for selected cases.

Find the JSON and JUnit XML files under `test-reports/parity/`. Use a fresh
`PARITY_REPORT_DIR` per run if collecting results yourself. Copy the JSON
`replay` command to rerun one case. For a candidate failure, also set
`PIPENV_PARITY_CANDIDATE=1` on the same revision.

## Investigate a failure

1. Check the revision, host, Python version, case and both backend outcomes.
   Missing dispatch evidence, timeouts and incomplete reports require investigation
   even when both subprocesses exited with the same code.
2. Read the first differing category, package and field. Compare the fixture
   with the expectation before assigning the defect to pip or pure-python.
   A `pair` difference alone does not identify which backend is wrong.
3. Reproduce with local inputs. Attach the command, exact SHA and reviewed,
   sanitized case JSON to the backend issue. Include the smallest synthetic
   fixture that reproduces the mismatch. Keep environment dumps, private URLs,
   full locks and raw subprocess output out of the issue.
4. Hold #6894 until the failing case passes or a permitted difference is reviewed.
   Keep explicit backend selection working during triage.

| Case | First check |
| --- | --- |
| `private_index` | Compare the default and development groups against the private wheel digest, even when versions match. |
| `artifact_existing`, `artifact_absent` | Confirm the missing artifact causes a download failure and leaves the previous lock bytes or absence intact. |
| `direct_wheel` | Check the resolved local file identity and its expected digest. |
| `direct_git` | Check commit, subdirectory and editability independently of installation success. |

## Review exceptions

Follow the [parser parity precedent](../../tests/unit/test_pep691_parity_known_diffs.md)
and justify every intentional difference. Only an exact pairwise marker spelling
difference is eligible in [the ledger](../../tests/parity/exceptions.json).
Check marker semantics first. The comparator samples the host and synthetic
CPython 3.11–3.15 environments on Linux, macOS and Windows. Agreement on those
samples cannot establish equivalence on every target or replace real OS runs.

Record a unique ID, case, target, category, package, backend `pair`, field
`markers`, exact expected and actual expressions, rationale, Pipenv issue URL
and a future ISO date in `deadline`. Review before that date. Expired entries
fail on the deadline. Remove obsolete entries after checking usage across the
complete matrix. Never waive an independent expectation, a marker truth change,
a missing digest or an incorrect source.

## Decide whether to promote

During calibration, review the Ubuntu 3.12 PR job even when it is advisory.
Require all five core families and the comparator mutation tests to pass before
maintainers enable enforcement with `PARITY_ENFORCE=1` and require the check.

The extended matrix runs nightly on Linux, macOS and Windows with Python
3.11–3.15. Dispatch the Resolver parity workflow with the full candidate SHA
for release evidence. Locally, on that checkout, run the candidate check with

```sh
PIPENV_PARITY_CANDIDATE=1 python -m pytest tests/integration/test_resolver_parity.py -vv
```

Confirm the implicit default matches explicit pure-python for core cases and
the explicit pip override still dispatches to pip. Require two consecutive
complete green matrix runs on the same candidate SHA, zero unexplained
differences, reviewed active exceptions and maintainer sign-off. A missing
report, skipped required case or incomplete target matrix blocks promotion.
