``PIPENV_PYTHON`` selects the Python of new virtualenvs again and no longer replaces existing ones.
Since 2026.5.0, it counted as ``--python``:
every ``pipenv run`` deleted a virtualenv with another Python version,
and with a value such as ``python3``, any virtualenv (#7043).
