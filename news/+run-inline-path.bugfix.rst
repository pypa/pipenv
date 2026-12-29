When a Pipfile script extends its ``PATH`` with ``$PATH`` or ``${PATH}``,
child processes can now find executables on the inherited path.
This also applies to individual steps in a list of commands.
