The default ``pure-python`` resolver now checks ``Requires-Python`` against the full Python version, as the ``pip`` backend does.
It used to compare only ``X.Y``, so on Python 3.12.10 it rejected releases that need ``>=3.12.1`` and locked releases that need ``<=3.12``, which then failed to install.
Bounds without a wildcard, such as ``>3.12``, ``!=3.12``, ``<=3.12`` and ``==3.12``, are now locked as ``python_full_version`` markers, so ``pipenv sync`` neither skips a package that supports the running Python nor installs one that does not.
