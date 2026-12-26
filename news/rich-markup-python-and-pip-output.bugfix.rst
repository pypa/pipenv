Print Python paths, requirement lines, pip output and resolver errors as they are.
Text in square brackets was read as Rich markup:
``pipenv install --verbose`` showed ``requests[socks]`` as ``requests``,
and ``pipenv --python`` with an interpreter in a directory like ``/opt/[/x]/bin``
failed with ``MarkupError``.
A failed ``pipenv upgrade`` no longer prints ``[bold][red]ERROR[/red][/bold]``.
A failed virtualenv creation no longer prints ``[red]`` and ``[/red]`` around the error.
Compiler errors such as ``foo.c:100:5`` in pip or pyenv output no longer show an emoji.
