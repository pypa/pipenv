# Resolver parity before the 2027 default change

Status is proposed. This is a release gate for [#6894](https://github.com/pypa/pipenv/pull/6894)
and supports the [2027 roadmap](https://github.com/pypa/pipenv/discussions/6896).
It can land while pip is still the default.

## Problem and outcome

A passing suite for each resolver can still hide differences between their locks.
For example, both can select the same version of a private dependency while
choosing different indexes. A maintainer reviewing a default change needs a
reproducible answer to three questions for each project.

1. Did both backends resolve or reject the project as expected?
2. For each category and target, would users install the same distributions
   from the intended sources with the expected hashes?
3. If a difference is intentional, where is the decision recorded?

Run a small offline corpus on every PR. Block new unexplained differences.
A maintainer should be able to reproduce any failure using the case ID and one
pytest command. Keep the existing full backend jobs and parser-level
[parity fixtures](../../tests/unit/test_pep691_parity_fixtures.py).

## Scope

Compare explicit `pipenv lock --backend pip` and `--backend pure-python` on
the same interpreter and fixture snapshot. Start with Pipfile and Pipfile.lock
to isolate resolution from format conversion. Add standard manifests after
[#6993](https://github.com/pypa/pipenv/pull/6993) lands. Keep uv installer
compatibility, performance budgets, public index availability, resolver
fallback and changes to selection policy outside this gate.

## Case contract

Each case declares a stable ID, fixture builder, manifest, target environments,
expected outcome, required and forbidden pins per category, and expected
artifact digests or immutable source identities. A negative case declares
the failure class and relevant package names. A successful result from both
resolvers can still fail the independent expectations.

| Case family | Fixture and required observation |
| --- | --- |
| Backtracking | The newest parent conflicts with a second root. Both choose the older compatible parent and the same leaf. |
| Unsatisfiable | Two roots require disjoint leaf ranges. Both reject the conflict and leave an existing lock byte-identical. Repeat without a lock and require no new file. |
| Release policy | Stable, prerelease and yanked wheels share an index. Check the default, explicit prerelease opt-in and exact yanked pin separately. |
| Python and markers | Vary Requires-Python and a platform-conditional child. Check active pins on each target and retain excluded markers for comparison. |
| Extras and categories | A shared leaf is constrained by default, dev and docs. Check extras, category membership and the default constraint in each group. |
| Index identity | Two local indexes offer the same name and version with different bytes. Pin the transitive package to the private index and require its digest. |
| Direct references | Use a local Git repository pinned by commit, a wheel URL and an editable directory. Assert the revision, subdirectory, editability and relative identity. |
| Artifacts | Offer multiple wheels and an sdist. Compare the complete digest set. A missing required artifact must fail without publishing a partial lock. |
| Repeatability | Lock twice with the same backend and inputs, then with a fresh cache. Compare results before comparing backends. |

## Implementation sequence

1. **Build the runner.** Reuse `pipenv_instance_file_pypi` and
   [package_fixtures.py](../../tests/integration/package_fixtures.py).
   Construct artifacts once per case. Give each backend a separate checkout,
   virtualenv, home and cache. Use file indexes or the loopback fixture.
   Remove inherited backend, mirror and index overrides. Disable prompts.
   Explicitly check the backend selected in diagnostics. Run both sides even
   if one fails. A timeout, crash or missing backend fails the case.
2. **Compare observable results.** Canonicalize names, sort unordered hashes
   and extras, and replace fixture roots with stable aliases. Keep category,
   version including local suffix, marker, source, revision, editability and
   artifact identities. Evaluate markers against a documented target matrix
   covering Windows, macOS and Linux and supported Python minors. Report
   distinct marker expressions even if sampled truth tables agree. Distinguish
   explicit pins from inferred index labels. Never discard a source change.
3. **Prove the comparator.** Unit tests must detect a changed hash, missing
   package, wrong index, lost group, different revision, changed marker truth
   value and unexpected success. Ordering and temporary paths alone must pass.
   Compare failures by type and affected requirements, ignoring terminal
   rendering. Never count two unrelated nonzero exits as agreement.
4. **Add cases and CI.** Start with backtracking, unsatisfiable constraints,
   markers, extras and private indexes. Add the remaining rows before the
   release candidate. Include one install-and-inspect check per source family
   in the extended run to detect equivalent-looking but unusable locks.

## Triage and reporting

Emit a short diff keyed by case, target, category, package and field. For
example, a reviewer should see that the docs group resolved leaf 1.2 under pip
and 1.3 under pure-python. Upload sanitized JSON and JUnit reports with backend
and interpreter versions, outcomes, expected values and the reproduction
command. Never upload environment dumps, credentials, authenticated URLs or
raw resolver logs. Use synthetic credentials for private fixtures.

Document accepted differences alongside the cases following the
[parser precedent](../../tests/unit/test_pep691_parity_known_diffs.md).
Require an exact case, target, field, values, rationale, tracking link and
review deadline. Fail on an expired or unused exception. Never allow broad
expected failures, missing integrity checks or a package from the wrong index.
Fix the incorrect backend when an independent expectation fails.

## Rollout and acceptance

- The proposed local command is
  `python -m pytest tests/integration/test_resolver_parity.py -k backtracking -vv`.
  It must reproduce the CI result without public network access.
- Run the small corpus on Ubuntu with Python 3.12 on every PR. Publish reports
  during initial calibration. Make the job required once all five initial
  families pass and the comparator mutation tests are green.
- Run the complete corpus nightly and on release candidates across the
  supported OS and Python matrix. Record unsupported combinations explicitly.
  A skipped required case or missing report blocks release review.
- Before changing the default, require two consecutive complete green runs,
  zero unexplained differences and maintainer review of every active exception.
  Repeat the core cases with the implicit default on the candidate and require
  the same results as explicit pure-python. Verify the pip override separately.
- If the gate fails, hold the default change. Preserve explicit backend selection
  and attach a minimal reproducer to the affected backend's issue.
