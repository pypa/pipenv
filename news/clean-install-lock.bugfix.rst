``pipenv clean`` and ``pipenv sync --clean`` now use the same lock file as
installation when both ``Pipfile.lock`` and ``pylock.toml`` exist.
If the selected pylock cannot be read, cleanup stops before uninstalling
any packages.
