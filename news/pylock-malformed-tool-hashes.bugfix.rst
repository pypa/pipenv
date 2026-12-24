``pylock --validate`` now reports a malformed package
``tool.pipenv.hashes`` value, and conversion raises
``PylockFormatError`` for it instead of splitting a string into
per-character hashes or crashing on a non-table ``tool`` value.
