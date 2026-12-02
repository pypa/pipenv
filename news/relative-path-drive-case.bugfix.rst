Local ``path`` dependencies are written to the Pipfile as relative paths
again on Windows when the shell reports the working directory with a
lowercase drive letter (``cd /d c:\proj`` in cmd.exe) or through a ``subst``
or mapped drive.  Both used to be mistaken for a different drive, so
``pipenv install -e .`` recorded the machine-specific absolute path instead
of ``.``.
