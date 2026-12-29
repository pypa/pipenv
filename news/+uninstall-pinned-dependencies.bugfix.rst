``pipenv uninstall`` no longer removes a package from the lock file while the installed release of another locked package still needs it.
This happened when a newer release of that other package had dropped the dependency.
