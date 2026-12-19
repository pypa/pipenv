When combining categories, ``pipenv requirements`` now treats names that differ
only in case or separators as the same project.
This prevents conflicting pins for names such as ``zope.interface`` and
``zope-interface`` in both locked and ``--no-lock`` exports.
