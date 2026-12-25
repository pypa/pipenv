Restore the Pipfile and lockfiles when ``pipenv uninstall <package>`` stops because its output is a closed pipe,
for example ``pipenv uninstall requests 2>&1 | head -1``.
The package was gone from the Pipfile but still in ``Pipfile.lock``.
