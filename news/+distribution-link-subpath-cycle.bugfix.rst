Distribution inspection now rejects link cycles that run through a
subpath (``a -> b/c`` with ``b -> a``), not only exact link-to-link
cycles.
