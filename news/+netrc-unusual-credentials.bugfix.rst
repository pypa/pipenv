Pass the credentials of all package indexes on to pip.
An index URL with only a token, such as ``https://token@host/simple``,
could make pip ignore the credentials of every index.
Whitespace, backslashes and leading double quotes in passwords were misread, too.
