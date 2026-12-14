``pipenv shell`` now reads the virtualenv's configured prompt name from
``pyvenv.cfg`` (``prompt = <name>``, written by virtualenv when ``--prompt``
is passed, which is what pipenv uses) when building the ``PROMPT``/``PS1``
environment. Venvs without a ``prompt`` key keep the previous behaviour of
using the venv directory name.
