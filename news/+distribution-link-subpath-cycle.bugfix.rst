Distribution inspection now rejects link cycles that run through a
subpath (``a -> b/c`` with ``b -> a``).
A path can still use the same directory link more than once if it resolves successfully.
