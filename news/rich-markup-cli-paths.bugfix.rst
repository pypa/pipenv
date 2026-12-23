Fixed bracketed paths and package names being parsed as Rich markup in
``pipenv --rm``, ``pipenv --py``, ``pipenv --venv``, ``pipenv open``,
``pipenv verify``, ``pipenv init`` and ``pipenv uninstall`` output, which
could swallow text or raise ``MarkupError``.
