Distribution inspection now rejects an sdist hard link whose target
does not resolve to a regular file member of the archive, since
such a link cannot be created when the archive is extracted.
