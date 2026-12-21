Match Pipfile keys to package names by their normalized form,
so ``pipenv uninstall my-pkg`` removes a ``"my.pkg"`` Pipfile entry
as it already did for ``my_pkg``.
The command used to uninstall the package from the virtualenv but keep it in the Pipfile and the lockfile.
