``pipenv install`` and ``pipenv upgrade`` now record a new or changed direct URL for a package that is already in ``pyproject.toml``.
The new URL used to be ignored.
A direct URL with an environment marker no longer fails with ``Failed to update pyproject.toml``.
``pipenv install <package>`` without a URL now replaces a direct URL requirement, as it already does in a Pipfile.
