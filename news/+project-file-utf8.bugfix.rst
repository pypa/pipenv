Write the virtualenv's ``.project`` file as UTF-8 instead of in the locale encoding.
On Windows, VS Code could not tell which project a virtualenv belongs to when the project's path has a character such as ``ü``.
When the code page lacks the character, such as ``Ł`` in cp1252, the ``pipenv install`` that creates the virtualenv crashed with ``UnicodeEncodeError`` (#7030).
