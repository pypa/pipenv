Changing a package that is already in the Pipfile, for example with ``pipenv install "requests==2.32"``, now keeps its position and the comment at the end of its line.
The package used to move to the end of the section, so a comment above it ended up over another package.
