``pipenv run`` no longer relies on a ``sys.argv`` sniff inside ``Project``
to decide whether to change the working directory. The chdir decision is
now threaded explicitly from the CLI entry point: the argument parser
builds the CLI state once the subcommand is known, and only non-``run``
commands construct their project with ``chdir=True``. ``pipenv/project.py``
no longer inspects ``sys.argv``; ``Project.__init__`` keeps its ``chdir``
keyword argument and callers pass the intent explicitly. Behavior for
``pipenv run`` (executes in the caller's current directory) and for all
other commands (chdir into the project directory) is unchanged.
