Writing ``Pipfile.lock``, ``pylock.toml`` or ``pyproject.toml`` through a symlink now updates the file that the symlink points to.
Pipenv used to replace the symlink with a regular file, so a shared lock file kept its old contents.
If ``Pipfile.lock`` and ``pylock.toml`` lead to the same file, Pipenv now reports an error and does not write either of them.
