Internal documentation-only change in ``pipenv/environments.py``: the three
import-time workarounds (``PYTHONDONTWRITEBYTECODE``,
``__PYVENV_LAUNCHER__`` pop, and the internal ``PIPENV_SHELL_EXPLICIT``
attribute backing the user-facing ``PIPENV_SHELL`` environment variable) now
carry failure-mode explanations instead of bare ``HACK`` comments. No behavior
changes; no user-facing environment variables were renamed.
