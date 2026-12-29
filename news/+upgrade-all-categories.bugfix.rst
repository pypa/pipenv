``pipenv upgrade --all`` and ``pipenv upgrade --categories "packages dev-packages"`` update the ``default`` section of the lock file.
Before, the old pins stayed there under the hash of the new Pipfile, so ``pipenv verify`` reported the lock as up to date.
