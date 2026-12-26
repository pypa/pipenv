Fix Pipfile entries that use the git SSH shorthand, such as ``{git = "git@github.com:org/repo.git", ref = "main"}``.
``pipenv lock`` failed with ``InvalidSchema``, and ``pipenv requirements`` and ``pipenv install --skip-lock`` dropped the repository from the URL (``git+git@main``).
The shorthand is now passed on as ``git+ssh://git@github.com/org/repo.git``, the form pip accepts.
An explicit ``ref`` replaces an inline revision before any URL fragment (#7028).
