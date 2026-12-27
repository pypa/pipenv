``--python`` stops with an error if the existing virtualenv can't be removed, for example because ``.venv`` is a symbolic link.
Since 2026.2.0, pipenv tried it again and again until a ``RecursionError`` (#7052).
