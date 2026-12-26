# Build and publish Python distributions

**Status** Proposed for the [2027 roadmap](https://github.com/pypa/pipenv/discussions/6896).
Can ship independently of [manifest migration](https://github.com/pypa/pipenv/pull/6993)
and the [resolver change](https://github.com/pypa/pipenv/pull/6894).

## Problem and outcome

A library maintainer can test a project in Pipenv today, then has to choose
build tools, identify the right files in a potentially stale dist directory
and configure an upload separately. Pipenv's own
[release tasks](https://github.com/pypa/pipenv/blob/main/tasks/release.py) use PyPA build and Twine for these steps.

A maintainer should be able to build once, inspect exactly what would ship,
try TestPyPI and promote the same bytes to PyPI. A CI publisher should be able
to upload files without running project code or installing project dependencies.

## Proposed workflow

```console
$ pipenv build
$ pipenv publish --dry-run --repository testpypi
$ pipenv publish --repository testpypi
$ pipenv publish --repository pypi
```

For a clean CI job without a checkout, accept explicit distribution paths.

```console
$ pipenv publish --non-interactive --repository internal dist/acme-1.2.0.tar.gz dist/acme-1.2.0-py3-none-any.whl
```

## Build contract

- Delegate to [PyPA build](https://build.pypa.io/en/stable/how-to/basic-usage.html).
  Respect the project's backend. Default to an isolated sdist build followed
  by a wheel built from that sdist. Support wheel-only, sdist-only, an output
  directory and explicit opt-out of isolation.
- Accept a buildable project even when a sibling Pipfile manages its environment.
  Never initialize a manifest, relock or convert locked pins into package metadata.
- Build into a fresh staging directory. Validate names and versions from the
  distributions, including dynamic versions. Reject conflicting artifacts before
  replacing any output. Preserve unrelated files.
- Record the successful output paths, normalized name, version, sizes and SHA-256
  digests in local Pipenv state scoped to the project. Invalidate the previous
  selection when a new build starts. Report the files in human and JSON output.

## Publish contract

1. Select explicit paths or the last successful build for this project.
   Never implicitly glob dist. Reject missing, changed, duplicate or mixed-release
   files. Without a saved selection, explain how to build or pass files.
   A saved selection cannot protect against malicious local changes.
2. Resolve the destination using an explicit repository name, then Twine's
   repository settings, then PyPI. Reject conflicting name and URL overrides.
   Display the effective host and path without credentials. Never derive an
   upload target from an installation index or fall back after an upload error.
3. Run [Twine's strict checks](https://twine.readthedocs.io/en/stable/#twine-check)
   on the entire selection. Show the target, release, files and digests.
   Dry run stops here, without network, credential lookup or backend execution.
   It cannot guarantee repository acceptance.
4. Require confirmation for interactive upload or explicit noninteractive mode
   in CI. Delegate credentials and transport to Twine, supporting API tokens,
   keyring and named repositories in .pypirc. Never save secrets in project
   files, reports or logs. Require HTTPS for remote uploads.
5. Recheck the selected bytes before upload. Report uploaded, skipped, failed
   and unattempted files separately. Stop on failure and return nonzero.
   Never retry the whole release implicitly. Offer explicit --skip-existing
   only where supported, and never assert that a skipped file is byte-identical.

A later --build convenience option runs the same build first. Reject it with
dry run or explicit paths. Keep build credentials separate from upload credentials.
A combined local invocation requires a trusted project. Recommend separate
jobs for CI, since build backends execute project-controlled code.

## Delivery and acceptance

| Increment | Evidence required to ship |
| --- | --- |
| Build | Build setuptools and hatchling fixtures, including one with a dynamic version. Install the resulting wheel in a clean environment and import it. A broken sdist must fail the default build. |
| Preview | Seed dist with an older release. Select only the new files. Modify one byte, mix versions or introduce invalid metadata and observe zero upload attempts. Test dry run with network and keyring blocked. |
| Upload | Use a recording test repository to compare preview digests with received bytes. Exercise authentication failure, duplicate files and a second-file failure. Confirm failure never redirects to PyPI and logs contain no test token. |
| Adoption | Document TestPyPI promotion. In a separate change, register Pipenv's trusted publisher before switching its [release workflow](https://github.com/pypa/pipenv/blob/main/.github/workflows/pypi_upload.yml). Exercise a staging release before removing token use. |

For CI follow the [PyPA publishing action](https://github.com/pypa/gh-action-pypi-publish).
Transfer tested artifacts to a dedicated publishing job. Restrict OIDC write
permission to that job and retain its attestation support. Routine tests must
never publish real packages.

## Decisions and limits

Choose an optional installation extra or isolated tooling environment after
measuring startup cost and reviewing dependency policy. Until approved, use
explicitly provisioned tools and give actionable errors when missing.
No new build backend, token store, signing service, automatic version bump
or bulk workspace release. [Authoring](authoring-prd.md) supplies metadata.
[Supply chain checks](supply-chain-security-and-reproducibility-prd.md)
cover dependency artifacts separately.
