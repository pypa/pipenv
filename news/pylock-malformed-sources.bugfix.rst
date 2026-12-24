``pylock --validate`` now reports a malformed ``sources`` value, and
conversion raises ``PylockFormatError`` for it instead of splitting a
string into per-character sources or a table into its keys. Each source
must carry a non-empty ``name`` and a parseable ``url``, and a malformed
package ``index`` URL is likewise rejected in both paths instead of
crashing or surfacing later as a ``KeyError``.
