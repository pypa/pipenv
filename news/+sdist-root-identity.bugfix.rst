``inspect_distribution`` now rejects sdists whose top-level directory
names a different project or version than their ``PKG-INFO`` metadata,
mirroring the wheel ``.dist-info`` identity check.
