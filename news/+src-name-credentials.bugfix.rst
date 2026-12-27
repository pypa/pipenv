Generate new index source names from the hostname and any non-default HTTP or HTTPS port (#7051).
This keeps credentials out of generated names in the Pipfile and lockfile.
The source URL itself is unchanged, so use environment variable placeholders for credentials.
