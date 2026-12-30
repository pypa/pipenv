Pipenv 2027 uses the ``pure-python`` resolver backend by default.
To continue using pip's resolver, pass ``--backend pip`` to ``pipenv lock``,
set ``PIPENV_RESOLVER=pip``, or set ``resolver_backend = "pip"`` in the
``[pipenv]`` section of your Pipfile.
