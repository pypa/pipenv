If ``pipenv upgrade`` or ``pipenv update`` cannot resolve a named package, ``pyproject.toml`` is now restored, like a ``Pipfile``, unless somebody else edited it meanwhile.
Before, it kept the new requirement, and ``pipenv install --deploy`` failed afterwards.
The command also warned that the file was edited while pipenv was running, although nobody else had changed it.
Both commands also check for edits after writing the temporary file,
just before replacing ``pyproject.toml``.
