Normalize underscores in package names that contain ``git``, ``hg``, ``svn`` or ``bzr``,
so that ``pipenv uninstall python-gitlab`` removes a ``python_gitlab`` Pipfile entry
and ``pipenv lock`` writes the lockfile key ``python-gitlab``.
