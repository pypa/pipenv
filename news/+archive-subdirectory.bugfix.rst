The default ``pure-python`` resolver now uses ``#subdirectory=`` of an archive URL, as in ``pkg = {file = "https://example.org/repo.tar.gz#subdirectory=python"}``.
It read the project in the archive's root folder instead, so locking failed or used the name and dependencies of another package.
