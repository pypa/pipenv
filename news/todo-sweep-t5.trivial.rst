``pipenv shell`` now reads the virtualenv's configured prompt name from
``pyvenv.cfg`` (``prompt = <name>``, written by virtualenv when ``--prompt``
is passed, which is what pipenv uses) when building the ``PROMPT``/``PS1``
environment. Missing or unreadable settings fall back to the virtualenv
directory name. Pipenv replaces characters outside letters, numbers,
spaces, dots, hyphens and underscores in the label with underscores.
