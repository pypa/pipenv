Preserve percent escapes in explicit ``file:`` URLs when writing the Pipfile.
A filename containing ``#`` or a literal ``%20`` could otherwise point to a
different path when Pipenv read the URL back.
