Reject distribution artifacts whose archive members conflict on disk -- a file and a directory landing on the same path, or a member landing under a file member -- during ``inspect_distribution`` validation.
Repeated wheel directory entries are accepted even when only the Unix mode identifies them as directories (#7118).
