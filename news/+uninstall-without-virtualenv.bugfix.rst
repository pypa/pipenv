Create the missing virtualenv before ``pipenv uninstall <package>`` resolves the remaining packages,
as ``pipenv lock`` and ``pipenv clean`` do.
The command no longer fails with ``RuntimeError: location not created nor specified``
in a project that has no virtualenv.
