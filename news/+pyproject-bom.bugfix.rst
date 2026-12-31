Accept a ``pyproject.toml`` saved as UTF-8 with a byte order mark (BOM) in
``pipenv lock``, ``install``, ``uninstall``, ``upgrade``, ``version`` and
``init --package``.
Before, ``pipenv lock`` stopped with "Invalid statement (at line 1, column 1)".
