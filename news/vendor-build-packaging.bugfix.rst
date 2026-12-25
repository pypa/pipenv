Fix a ``NameError`` when Pipenv uses virtualenv to prepare source distribution metadata.
Remove Pipenv's direct runtime requirement on ``packaging``,
which was added for a setuptools compatibility issue in #6205.
