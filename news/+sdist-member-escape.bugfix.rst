``inspect_distribution`` now rejects sdist members and link targets
that escape the top-level directory through ``..`` segments,
including a second root beside a legacy root-level ``PKG-INFO``
in zip sdists.
