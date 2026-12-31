``pipenv install -r`` now restores the Pipfile and lock files when it fails, and removes a Pipfile that it created.
Previously the imported packages stayed in the Pipfile, so the next ``pipenv install --deploy`` failed too.
The import is kept if ``pylock.toml`` cannot be generated or written.
If something else saves the Pipfile before the import is written, the command stops to preserve the edit.
If that happens later and the command fails, the files stay as they are and a warning says so.
