Locking now fails when a Pipfile entry for a path or URL has a different name than the package it points to.
With the pip resolver, Pipenv could drop the path, then lock and install the version with that name from the package index.
The error names the package, so that the entry can be renamed.
