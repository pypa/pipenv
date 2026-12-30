The default ``pure-python`` resolver now locks a package whose ``Requires-Python`` is ``==3.*`` with a marker that matches Python 3.
It used to write ``python_version == '3'``, which is never true, so ``pipenv sync`` and ``pipenv install`` silently skipped the package.
