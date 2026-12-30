# Resolver Backends

Pipenv resolves your `Pipfile` into a lock file using a pluggable resolver backend. The backend decides *how* dependencies are resolved; the lockfile it produces has the same format whichever backend you use.

| Backend | Description |
|---------|-------------|
| `pure-python` | The default as of Pipenv 2027. An in-tree resolver that reads index metadata directly. |
| `pip` | Pipenv's vendored, patched copy of pip's resolver. |
| `uv` | Delegates resolution to [uv](https://docs.astral.sh/uv/), a fast resolver written in Rust. Requires `uv` on your `$PATH`. |

## Selecting a Backend

In order of precedence:

1. A command-line option: `--backend` on `pipenv lock`, or `--resolver` on any command that locks (`install`, `update`, `upgrade`, `uninstall`, `lock`):

   ```bash
   $ pipenv lock --backend uv
   $ pipenv install requests --resolver uv
   ```

2. The `PIPENV_RESOLVER` environment variable:

   ```bash
   $ PIPENV_RESOLVER=uv pipenv lock
   ```

3. The `resolver_backend` setting in the `[pipenv]` section of your `Pipfile`, which applies to everyone working on the project:

   ```toml
   [pipenv]
   resolver_backend = "uv"
   ```

If none of these is set, Pipenv uses `pure-python`. To use the previous
default for one lock, run `pipenv lock --backend pip`. To keep using it for
a project, set `resolver_backend = "pip"` in the `[pipenv]` section of its
`Pipfile`.

## The pure-python Backend

Upgrading Pipenv does not require regenerating a committed `Pipfile.lock`.
Use `pipenv sync` to install its pins. An explicit relock can add source
metadata such as `"index": "pypi"` to transitive packages, even when their
versions and hashes stay the same.

The pure-python backend resolves dependencies with Pipenv's own in-tree
resolver, reading the configured indexes' simple (PEP 503/691) metadata.
Direct references (PEP 508 `name @ url`, VCS references such as
`git+https://…@ref`, archives and wheels by URL, local paths, and
`-e`/editable sources) are prepared by the backend itself: the artifact is
cloned or downloaded, its `Requires-Dist` metadata is read (building it
with PEP 517 when needed), and those requirements are resolved exactly
like registry requirements — including transitive direct references, VCS
subdirectories, extras and markers. The lockfile records them as
`git`/`file`/`path`/`editable` entries, mirroring pip's output.

If a direct reference cannot be prepared (e.g. the VCS or archive cannot
be fetched, or its metadata cannot be built), the lock fails with a
`--backend pip` hint instead of silently falling back.

When the index reports a [PEP 792](https://peps.python.org/pep-0792/) project
status, `pipenv lock --backend pure-python` warns on stderr once per archived
or deprecated project, even if several categories use it.
This does not affect version selection or lockfile contents.
If a quarantined project has no available files, the resolution error includes
the index's reason when provided.
The pip and uv backends retain their own reporting behavior.

## The uv Backend

### Installing uv

Pipenv does not bundle uv. Install it with any of:

```bash
$ pip install uv
$ pipx install uv
$ curl -LsSf https://astral.sh/uv/install.sh | sh
```

If the `uv` backend is selected and `uv` is not on your `$PATH`, locking fails with an error explaining how to install it. Pipenv never silently falls back to another backend.

### What It Does

The `uv` backend resolves with `uv pip compile` against your project's virtualenv interpreter, so it targets the same single environment the `pip` backend does (including the `python_full_version` from `[requires]`). It keeps Pipenv's semantics:

- **Index restriction.** A package without an `index` key resolves only from the first `[[source]]`. A package with `index = "name"` resolves only from that source. Other sources are never searched implicitly, which protects against dependency-confusion attacks. This also applies when a category depends on a package pinned to an index in another category. To guarantee that, such a package takes part in resolving every non-default category, even one that turns out not to need it, and is left out of that category's lock section in that case.
- **Hashes.** Every distribution of each pinned version is hashed, so the lockfile installs on other platforms.
- **Markers.** Markers on `Pipfile` entries are kept and carried over to the dependencies those packages introduce. A package whose markers exclude the current platform is still recorded in the lockfile.
- **Categories.** Non-default categories such as `[dev-packages]` are resolved consistently with the versions locked for `[packages]`.
- **Credentials.** Credentials in source URLs, `.netrc` files, and `PIPENV_KEYRING_PROVIDER` work as they do with the `pip` backend.

Installation (`pipenv install`, `pipenv sync`) still uses pip, whichever backend produced the lockfile.

### Differences From the pip Backend

The `uv` backend picks the same versions as the `pip` backend in the vast majority of projects, but the lockfiles are not always byte-for-byte identical:

- The `pip` backend adds each package's `Requires-Python` to its `markers` (for example `python_version >= '3.9'`). The `uv` backend does not. These markers are always true for the environment the lockfile was created for.
- For a direct `file` URL dependency, the `uv` backend records only the hash of that file.
- Options passed with `--extra-pip-args` are ignored, with a warning.

Switching backends on an existing project can therefore produce a small lockfile diff on the next `pipenv lock`.
