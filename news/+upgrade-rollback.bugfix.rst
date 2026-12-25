Restore the Pipfile and lockfiles when ``pipenv upgrade <package>`` or ``pipenv update <package>`` fails
before the lock is written, for example when no version matches.
The new version was already in the Pipfile but not in ``Pipfile.lock``,
so the next ``pipenv install --deploy`` failed.
A Pipfile that the failed command created is removed.
If ``pylock.toml`` cannot be generated or written, the new version stays in the Pipfile,
because the error can say to run ``pipenv lock``.
With ``--lock-only`` and no ``--index`` nothing is restored, because the Pipfile gets no new entry.
If something else saves the Pipfile meanwhile, the files stay as they are and a warning says so.
If pipenv detects an edit before writing the Pipfile, it stops to preserve the edit.
Rollback leaves lockfiles alone if pipenv did not publish them or their contents changed afterwards (#7027).
