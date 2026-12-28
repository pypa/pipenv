Distribution inspection for ``pipenv build`` and ``pipenv publish``
now reports encrypted or unsupported-compression archives as
ordinary distribution errors instead of tracebacks, rejects
sdists with multiple ``PKG-INFO`` candidates and metadata with
duplicate ``Name``/``Version`` fields, and treats case-variant
basenames as duplicate selections.
