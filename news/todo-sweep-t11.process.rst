Added a ``no-untagged-markers`` pre-commit gate (``pygrep``) that rejects
``TODO``/``FIXME``/``HACK`` markers in ``pipenv/`` and ``tasks/`` unless
they carry the blessed tags ``TODO(pylock)``, ``TODO(T_F.8)`` or
``TODO(swarm)``, documented in ``docs/dev/marker-tags.md``. The sweep also
reworded or removed every remaining untagged marker across the codebase:
resolver, marker and dependency helpers now carry no bare
``TODO``/``FIXME``/``HACK`` markers, and the acceptance suite
(``grep`` sweep, unit tests, pre-commit) is green. Development-process
change; no runtime behavior changes.
