Direct ``pylock.toml`` conversion now rejects ambiguous package source
shapes -- multiple direct sources, a direct source combined with
wheels/sdist, an empty version, and a package with no source, distribution, or version -- instead of
silently dropping a source or converting to an unpinned entry.
