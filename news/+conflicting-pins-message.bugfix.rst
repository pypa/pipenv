When ``pylock.toml`` would get two versions of one package, the error now says to check that the Pipfile has the change before ``pipenv lock``.
A failed ``pipenv install <package>`` puts the Pipfile back, so ``pipenv lock`` alone kept the old version.
