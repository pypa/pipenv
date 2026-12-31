Package name discovery for local projects now reads case-insensitive
METADATA/PKG-INFO ``Name`` headers without mistaking description text for
a header, understands annotated ``NAME: str = ...`` assignments in
setup.py, and no longer crashes on setup.cfg interpolation errors or
non-UTF-8 metadata bytes.
When a nested setup.py helper supplies the package name through a default
argument, discovery uses the value at definition time (PR #7184).
