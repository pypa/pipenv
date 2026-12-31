Package name discovery for local projects now reads case-insensitive
METADATA/PKG-INFO ``Name`` headers without mistaking description text for
a header, understands annotated ``NAME: str = ...`` assignments in
setup.py, and no longer crashes on setup.cfg interpolation errors or
non-UTF-8 metadata bytes.
