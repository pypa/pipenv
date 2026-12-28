Fixed package-name discovery for ``setup.py`` files using
``name=about["__title__"]``: the literal key ``__title__`` was reported
as the package name. Statically known dict values are now resolved, and
an ``exec()``-filled ``about`` dict leaves the name undetermined instead.
