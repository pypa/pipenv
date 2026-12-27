``--python`` with a name such as ``python3``, ``python3.12`` or ``pypy3`` keeps the virtualenv if it already uses that Python.
Since 2026.2.0, every command with such a name deleted the virtualenv and created an empty one (#7056).
