``pipenv uninstall --all-dev`` no longer stops with a ``NonExistentKey`` traceback
when the Pipfile has no ``[dev-packages]`` section.
It uses the primary lockfile, keeps unresolved Pipfile changes out of date,
and reports unreadable pylock files without a traceback (#7018).
