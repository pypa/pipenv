Distribution inspection now rejects wheel and zip sdist members landing
under a regular-file or symlink member spelled with a trailing slash,
matching the existing tar sdist check.
