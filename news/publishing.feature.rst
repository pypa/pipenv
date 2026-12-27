Add ``pipenv build`` and ``pipenv publish`` commands for building and
uploading distributions.
``pipenv build`` builds an sdist and wheel with the project's declared
build backend and records the artifacts in a saved selection under
``PIPENV_CACHE_DIR/publish/``. ``pipenv publish`` uploads the saved selection
(or explicit file paths) to a package index with a ``--dry-run`` preview,
HTTPS enforcement, and credential handling via keyring, ``.pypirc``,
or ``TWINE_*`` environment variables. See ``docs/publishing.md`` for the
full guide (PR #7025).
Publishing keeps long artifact names intact in upload reports and accepts
credentials-only PyPI and TestPyPI sections in ``.pypirc``.
