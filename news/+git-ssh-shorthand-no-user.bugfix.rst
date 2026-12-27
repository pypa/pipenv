Fix Pipfile entries that use the user-less git SSH shorthand, such as ``{git = "example.test:org/repo.git", ref = "main"}``.
The user is optional in git's scp-like syntax, but only the ``git@host:path`` form was expanded, so the user-less form reached pip as ``git+example.test:org/repo.git``, which pip does not read as a VCS URL.
It is now passed on as ``git+ssh://example.test/~/org/repo.git``, preserving the home-relative path; an absolute shorthand path (``git@host:/srv/repo.git``) also keeps a single slash instead of ``//srv``.
