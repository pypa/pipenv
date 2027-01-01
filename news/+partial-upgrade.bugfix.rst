Named installs and upgrades now keep shared dependencies compatible with
other packages in the same category (see #6281).
Pipenv tries to retain both direct and transitive pins, including the commits
of VCS dependencies, and reports other pins that change when resolving the
category together.
The pure-python resolver now reports a package that fails to build as a failed
resolution instead of an internal error.
An edited commit of a VCS dependency is no longer ignored when upgrading
another package.
