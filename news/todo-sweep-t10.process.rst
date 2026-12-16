Added a ``no-untagged-markers`` pre-commit gate (``pygrep``) that rejects
``TODO``/``FIXME``/``HACK`` markers in ``pipenv/`` and ``tasks/`` unless
they carry one of the blessed tags ``TODO(pylock)``, ``TODO(T_F.8)`` or
``TODO(swarm)``. The blessed tags, their gating initiatives and sign-off
dates are documented in ``docs/dev/marker-tags.md``. ``tests/`` is
deliberately not covered, matching the existing top-level pre-commit
``exclude`` trade-off. Development-process change; no runtime behavior
changes.
