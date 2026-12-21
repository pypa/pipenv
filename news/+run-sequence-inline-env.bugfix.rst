Run every command of a ``[scripts]`` entry written as a list
when its first command starts with an inline variable such as ``FOO=1``.
``pipenv run`` used to run only that first command and skip the rest.
