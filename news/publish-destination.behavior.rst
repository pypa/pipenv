``pipenv publish`` exits with code 2 when ``TWINE_REPOSITORY`` or
``TWINE_REPOSITORY_URL`` is empty or contains only whitespace.
Unset both variables to use the default PyPI destination (#7025).
