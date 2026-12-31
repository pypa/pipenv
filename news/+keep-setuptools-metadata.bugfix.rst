Pipenv no longer creates a ``pyproject.toml`` with a ``[project]`` table next to an existing ``setup.py`` or ``setup.cfg``.
setuptools prefers that table, so the package was built with a wrong name and version and without its dependencies. Pipenv creates a ``Pipfile`` there again.
