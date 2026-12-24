Converting a malformed ``pylock.toml`` on the install/sync path now
rejects non-string package names, versions, markers, hash values and
nested ``vcs.commit-id``/``subdirectory`` values, a non-array
``wheels`` or ``packages``, and malformed top-level
``requires-python``, ``extras`` and group lists with a format error
naming the field, instead of crashing or writing values such as
``==1`` and ``sha256:1`` into the Pipfile.lock entry. The structural
check runs before extras or dependency groups are read, and later
conversion errors surface as a CLI error rather than a traceback.
A ``None`` package field counts as absent, as it does in validation.
