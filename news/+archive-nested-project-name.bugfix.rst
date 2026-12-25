Take the package name of a source archive from the project in its root,
or from the one in ``#subdirectory=``,
which the Pipfile and the lock file now keep.
``pipenv install`` could use the name of a nested project instead,
such as ``examples/celery/pyproject.toml`` in the GitHub archive of Flask,
and then failed to lock.
Keep environment markers separate from file URLs even when
there is no space after the semicolon (PR #6985).
