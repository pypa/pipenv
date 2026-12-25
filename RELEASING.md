# Releasing Pipenv

To create a new release:

```
pipenv run invoke release.release
```

That step tags the release; the tag push then triggers
`.github/workflows/pypi_upload.yml`, which builds the distributions,
publishes them to PyPI, and creates the GitHub release.

## PyPI trusted publishing (OIDC)

The release workflow publishes via PyPI
[trusted publishing](https://docs.pypi.org/trusted-publishers/) (OIDC) —
it no longer uses a `PYPI_TOKEN` secret. The workflow has three jobs:

- `build` — builds sdist/wheel, uploads them as an artifact. No `id-token`
  permission.
- `publish` — downloads the artifact and runs `pypa/gh-action-pypi-publish`
  with `id-token: write` as its only permission. Attestations are enabled
  (the action default).
- `release` — creates the GitHub release (`contents: write` only), and only
  on a tag push.

### One-time prerequisite (manual, maintainer only)

Before any tag push can publish, a maintainer must register the trusted
publisher on PyPI at
<https://pypi.org/manage/project/pipenv/settings/publishing/> with:

- **Owner**: `pypa`
- **Repository**: `pipenv`
- **Workflow filename**: `pypi_upload.yml`
- **Environment**: *(leave blank unless the workflow is updated to use one)*

A tag push before this registration completes **fails at the publish step
with HTTP 403 — by design.** The build and release jobs are unaffected;
only the publish step fails, and no release is created.

### Staging verification (do this before the first real tag)

Manual runs always publish to TestPyPI. To stage a release:

1. Register the same trusted publisher on TestPyPI
   (<https://test.pypi.org/manage/project/pipenv/settings/publishing/>) —
   the registration is per-index.
2. Run the workflow from a branch:

   ```
   gh workflow run pypi_upload.yml --ref <branch>
   ```

3. Verify the package appears on TestPyPI and installs.

Only tag pushes create GitHub releases.

### Maintainer checklist for the switch-over

1. Register the trusted publisher on PyPI (see above).
2. Run the staging verification against TestPyPI (above); confirm success.
3. Merge the workflow change.
4. Tag the release; the tag push publishes via OIDC.
5. Verify the release on PyPI; confirm the GitHub release was created.

### Rollback

If trusted publishing fails in production, either:

- re-add a `user: __token__` / `password: ${{ secrets.PYPI_TOKEN }}` step
  (and the `PYPI_TOKEN` secret) to the `publish` job in
  `.github/workflows/pypi_upload.yml`, or
- fix/re-register the trusted publisher on PyPI (e.g. wrong workflow
  filename, wrong owner/repo) and re-run the failed workflow.

### `PYPI_TOKEN` retirement

The workflow no longer reads `PYPI_TOKEN`. The repository secret can be
deleted once **two** tag releases have been verified end-to-end (PyPI
upload + GitHub release) after this change lands.

### Routine CI

Routine CI (tests, lint, docs) never publishes anything. The only publish
path is the tag trigger of `pypi_upload.yml` (PyPI) and the manual
`workflow_dispatch` staging path (TestPyPI only).
