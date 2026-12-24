``pylock --validate`` now reports a malformed ``sources`` value, and
conversion raises ``PylockFormatError`` for it instead of splitting a
string into per-character sources or a table into its keys. A
non-string package ``index`` is likewise rejected during conversion
instead of crashing.
