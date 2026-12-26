Expand environment variables in ``WORKON_HOME`` and ``XDG_DATA_HOME`` again, as before 2025.0.0.
With ``$HOME/venvs``, every command that looks for the virtualenv crashed with ``AttributeError``,
and on Windows ``%USERPROFILE%\venvs`` was not expanded (#7033).
