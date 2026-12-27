Accept a ``PIPENV_CACHE_DIR`` that starts with ``~``, contains variables or is relative.
Locking failed with an ``AssertionError`` from pip.
``--clear`` also clears the cache of the pure-python resolver on macOS and Windows,
which was in a different directory.
``pipenv --clear`` refuses to remove a ``PIPENV_CACHE_DIR`` that is or contains the home,
project or current directory (#7040).
