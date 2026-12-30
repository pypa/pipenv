Distribution inspection now rejects members and link targets with a
path component over the 255-byte filesystem limit, which could never
land on disk as named.
