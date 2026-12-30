``pipenv build``/``publish`` wheel inspection now normalizes member
paths and case-folds the ``.dist-info`` suffix when checking for
top-level metadata directories, rejecting extra ``.dist-info``
directories hidden via ``..`` traversal segments, mixed/uppercase
``.DIST-INFO`` spellings, or Unix directory entries without a trailing
slash.
