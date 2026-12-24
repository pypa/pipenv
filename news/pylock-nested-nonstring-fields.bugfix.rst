``pylock --validate`` now rejects non-string nested package fields
(``vcs``/``directory``/``archive``/``sdist``/``wheels`` names, URLs,
subdirectories, and hash values), and ``check_environment()`` raises a
format error instead of crashing on non-string ``requires-python``,
``environments``, ``marker``, or package ``name`` values.
