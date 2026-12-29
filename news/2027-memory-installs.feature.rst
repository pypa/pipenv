Set ``PIPENV_VENV_IN_RAM=1`` to use a disposable virtual environment on Linux tmpfs.
An explicit RAM selection takes precedence over the project's ``.env`` file.
Pipenv warns when a RAM environment starts with less than 256 MiB available.
Set ``PIPENV_COMPILE_BYTECODE=deferred`` on any platform to skip pip's
install-time bytecode compilation, following the installer work in #7102.
