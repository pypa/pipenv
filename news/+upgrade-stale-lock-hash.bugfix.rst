``pipenv upgrade``, ``pipenv update <package>`` and ``pipenv install <package>`` no longer mark the lock file as up to date while the Pipfile has other packages or version specifiers that are not locked yet.
``pipenv verify`` and ``pipenv install --deploy`` accepted such a lock file and left packages out.
