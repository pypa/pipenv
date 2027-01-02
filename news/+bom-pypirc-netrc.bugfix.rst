Read the logins of a netrc file saved with a UTF-8 byte order mark,
both in the pure-Python resolver and when the package sources have credentials.
``pipenv publish`` explains that a ``.pypirc`` with this mark has to be saved without it,
because Twine cannot read it.
