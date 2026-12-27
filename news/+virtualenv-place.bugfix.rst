A virtualenv that is recreated for another ``--python`` stays where it was, for example in ``.venv``.
Before, the old one was deleted, the new one was created in ``WORKON_HOME``, and pipenv stopped with a ``FileNotFoundError``.
The same error came up if ``VIRTUAL_ENV`` was set to a directory that doesn't exist or is empty, for example after deleting an active virtualenv (#7058).
The built-in venv fallback reuses the same destination even after a partial creation, and paths containing symlinks followed by ``..`` retain their intended destination.
