Read a ``.pypirc`` or existing netrc file saved with a UTF-8 byte order mark,
instead of failing to parse it or copying the mark into the temporary netrc
file where it invalidates every entry.
