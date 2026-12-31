``pipenv uninstall`` no longer removes other packages with a dot in their name, such as ``ruamel.yaml``, from an existing ``Pipfile.lock``.
Older releases lock them under that name, while the default ``pure-python`` resolver returns ``ruamel-yaml``, so they looked unused.
