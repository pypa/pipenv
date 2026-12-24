Keep comments in the ``Pipfile`` when ``sort_pipfile`` is on.
Installing or uninstalling a package deleted all comments on their own lines in that section.
Updating a pin keeps its leading comments, and adding packages leaves section footers in place (#6970).
