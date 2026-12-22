``pipenv requirements`` now keeps pins whose compound ``sys_platform``
markers are provably disjoint (for example ``sys_platform == 'win32' and
python_version < '3.12'`` against ``sys_platform == 'linux'``) instead of
dropping one pin by category precedence.
