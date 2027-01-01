Installing or upgrading a package now also locks the packages in the same category again that do not accept the new versions of its dependencies.
Previously the command succeeded and left versions in the lock that do not work together, and ``pipenv verify`` and ``pipenv install --deploy`` accepted them.
A message names the packages that did not accept the new versions.
Pipenv reads the requirements of locked packages from the environment, so run ``pipenv sync`` before ``pipenv upgrade``.
