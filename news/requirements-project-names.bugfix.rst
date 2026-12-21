When combining categories, ``pipenv requirements`` now treats names that differ
only in case or separators as the same project.
This prevents conflicting pins for names such as ``zope.interface`` and
``zope-interface`` in both locked and ``--no-lock`` exports.
Within a category, entries with different environment markers are preserved
so pip can select the applicable version.
Across categories, mutually exclusive simple ``python_version`` comparisons
also keep both pins (#6929).
