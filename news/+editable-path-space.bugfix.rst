Editable local packages whose path contains a space (``pipenv install -e "./my pkg"``)
no longer fail to lock or sync with ``./my is not a valid editable requirement``:
the path is quoted in the requirements files pipenv hands to pip.
