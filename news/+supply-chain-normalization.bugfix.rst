Supply-chain source matching now resolves dot segments and
percent-encoded path segments before applying ``allow-source``
prefixes, so ``/simple/../evil`` can no longer satisfy a
``/simple`` allowlist entry.  IPv6 source references keep their
brackets, pylock entries whose names canonicalize to the same
project are rejected as duplicates, and a usable artifact digest
is no longer dropped when an unusable case-variant spelling of
its algorithm appears first.
