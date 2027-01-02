The pure-Python resolver now treats equivalent extra names such as
``Fast_X`` and ``fast-x`` as one extra.
This prevents duplicates in ``Pipfile.lock`` and conflicts with local wheels.
