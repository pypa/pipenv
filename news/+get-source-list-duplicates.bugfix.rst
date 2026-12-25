When searching multiple indexes, Pipenv passes each URL to pip once,
even if a PyPI mirror points to another configured index.
Trusted hosts now apply to the final index URL and respect explicit ports (#7002).
