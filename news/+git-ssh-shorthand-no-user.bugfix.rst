Fix Pipfile entries that use the user-less git SSH shorthand, such as ``{git = "github.com:org/repo.git", ref = "main"}``.
The user is optional in git's scp-like syntax, but only the ``git@host:path`` form was expanded, so the user-less form reached pip as ``git+github.com:org/repo.git``, which pip does not read as a VCS URL.
It is now passed on as ``git+ssh://github.com/org/repo.git``; an absolute shorthand path (``git@host:/srv/repo.git``) also keeps a single slash instead of ``//srv``.
