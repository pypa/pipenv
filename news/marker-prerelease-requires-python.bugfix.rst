``pipenv lock`` no longer crashes when a resolved package advertises a
pre-release ``Requires-Python`` bound such as ``>=3.12rc1``; the bound is
converted to a ``python_full_version`` marker keeping its suffix.
