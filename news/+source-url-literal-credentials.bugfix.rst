Stop encoding literal credentials a second time in a ``[[source]]`` URL that also holds an environment variable,
such as ``https://john%40example.com:${TOKEN}@host/simple``.
Only the expanded values are URL-encoded,
and the placeholder of an unset variable stays as written.
