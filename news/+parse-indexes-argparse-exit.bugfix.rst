Malformed index options in requirements files now stop ``pipenv install`` and ``pipenv init``
with a usage error identifying the file and line number (#6992).
``parse_indexes`` raises ``ValueError`` for missing values
and returns ``-h`` and ``--help`` as unparsed tokens.
