Back up a corrupt ``Pipfile.lock`` on Windows
when a ``Pipfile.lock.bak`` from an earlier corrupt lockfile is still there.
The rename used to fail with ``FileExistsError``,
so pipenv stopped instead of recovering the lockfile.
