Resolve literal dictionary updates when reading a package name from ``setup.py``.
If a later assignment makes the name unknown, allow metadata discovery to continue
instead of using the earlier name (#7088).
