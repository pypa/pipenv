Set ``PIPENV_VENV_IN_RAM=1`` to use a disposable virtual environment on Linux tmpfs.
Set ``PIPENV_COMPILE_BYTECODE=deferred`` on any platform to skip pip's
install-time bytecode compilation, following the installer work in #7102.
