Restore the Pipfile and lockfiles when ``pipenv uninstall <package>`` fails before the new lock is written,
for example when the remaining packages cannot be resolved.
The package was already gone from the Pipfile but still in ``Pipfile.lock``,
so the next ``pipenv install --deploy`` failed.
Several packages named in one command are now removed before the rest is resolved,
so packages that no longer resolve can be uninstalled together.
