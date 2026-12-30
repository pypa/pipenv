When the Pipfile lists a package under several spellings, such as ``My_Tool`` and ``"my.tool"``, changing it now keeps the comments above the removed entries with the remaining one.
They used to end up over the next package.
Preserve single-package updates when sorting a Pipfile with dotted package keys. (#7173)
