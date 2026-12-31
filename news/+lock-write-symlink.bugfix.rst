Writing ``Pipfile.lock``, ``pylock.toml`` or ``pyproject.toml`` through a symlink now updates the file that the symlink points to.
Pipenv used to replace the symlink with a regular file, so a shared lock file kept its old contents.
