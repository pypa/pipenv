``pipenv audit`` installs pip-audit without asking if ``PIPENV_YES`` is set.
If nobody can answer the question, for example in CI, it says how to install pip-audit
instead of crashing with ``EOFError`` (#7039).
