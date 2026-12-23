Fixed the ``os_name`` shorthand marker being dropped when a Pipfile entry
is converted to a pip install line, so an ``os_name``-gated dependency is
no longer treated as unconditional.
