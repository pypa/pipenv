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

### Registration and staging

Before switching production releases, coordinate with the Pipenv project
owners on [PyPI](https://pypi.org/manage/project/pipenv/settings/publishing/)
and [TestPyPI](https://test.pypi.org/manage/project/pipenv/settings/publishing/).
Each index needs its own GitHub trusted publisher registration.

| Setting | Value |
| --- | --- |
| Owner | `pypa` |
| Repository | `pipenv` |
| Workflow filename | `pypi_upload.yml` |
| Environment | Leave blank for this workflow |

Keep the token workflow in production until registration and staging succeed.
If GitHub does not yet allow manual runs, enable the staging trigger on the
default branch separately while keeping production authentication unchanged.

1. Choose a reviewed branch whose version is available for a new upload on
   TestPyPI. Confirm that its manual runs target TestPyPI only.
2. Run `gh workflow run pypi_upload.yml --repo pypa/pipenv --ref <branch>`.
3. Verify the wheel and source archive on TestPyPI, install the wheel in a
   clean environment and confirm the expected version. The GitHub release
   job should be skipped.
4. After staging succeeds and production registration is confirmed, merge
   the migration. Verify both PyPI and the GitHub release on the next tag.

### Recovery

If authentication fails, check the registration against the workflow and
review the index for any files already published before retrying. A failed
publish prevents the GitHub release job from running.

Keep the existing `PYPI_TOKEN` secret available for rollback until two tag
releases have succeeded end to end. If necessary, restore the previous
token-based release workflow through a reviewed change.
