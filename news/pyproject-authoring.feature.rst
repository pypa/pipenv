Add ``pipenv new`` (scaffold a library or application project, fully
offline), ``pipenv init --package`` (adopt ``pyproject.toml`` distribution
metadata in an existing directory with a preview and confirmation) and
``pipenv version`` (show or set ``[project].version``). ``pipenv install``,
``pipenv uninstall`` and ``pipenv upgrade`` now accept ``--group`` and
``--optional`` to edit ``[dependency-groups]`` and
``[project.optional-dependencies]`` in ``pyproject.toml`` (PEP 621,
PEP 735, PEP 440).
