Installing or upgrading a package no longer fails with "Conflicting entries" when ``pylock.toml`` already locks the same version of one of its dependencies, from the same index, for the development group.
For example, ``pipenv install black`` failed after ``pipenv install --dev pytest`` in a new project.
Installing optional dependencies that share such a package works too.
