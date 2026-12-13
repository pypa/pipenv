Lock a package whose ``Requires-Python`` is a major-only wildcard such as ``==3.*``
with the marker ``python_version >= "3.0" and python_version < "4.0"`` instead of
``python_version == "3"``, which matched no interpreter, so ``pipenv sync`` skipped it.
The comma-separated clauses of ``Requires-Python`` must now all hold when bounds are merged:
``>=3.6, >=3.8`` gives ``python_version >= "3.8"``.
