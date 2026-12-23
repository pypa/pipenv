Preserve quotes and backslashes in editable paths such as ``./O'Brien``
when running ``pipenv lock`` and ``pipenv sync``.
``pipenv requirements`` now quotes these paths for ``pip install -r``.
