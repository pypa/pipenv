``HackedPythonVersion`` now restores the prior ``PIP_PYTHON_PATH`` state on
exit (unset if unset on entry, the previous value otherwise) instead of
leaking the override into subsequent resolver code, and it is a no-op when
constructed with a falsy ``python_path``.
