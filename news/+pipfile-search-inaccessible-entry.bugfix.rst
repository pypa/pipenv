Pipenv commands no longer fail with an ``OSError`` traceback when the current directory or one of its parents contains an entry that cannot be accessed, such as a stale mount or a socket on Windows.
