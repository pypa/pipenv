``pipenv activate`` now prints a line that works on Windows: the PowerShell
form quotes the virtualenv path instead of escaping spaces with a backslash,
and the Git Bash form uses forward slashes and the ``Scripts`` directory
instead of ``bin``.  A path such as ``C:\Users\Jae Min\.virtualenvs\...``
used to make both shells report that the script was not found.
