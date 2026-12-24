Converting a ``pylock.toml`` package that carries both
``archive.hashes`` and ``tool.pipenv.hashes`` now keeps both hash
sets in the Pipfile.lock entry, deduplicated, instead of silently
dropping the archive hashes.
