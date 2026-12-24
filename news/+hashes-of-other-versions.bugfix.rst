Only lock the hashes of the pinned version for packages from private indexes.
For ``==1.0``, ``Pipfile.lock`` also got the hashes of versions such as 1.0.1 and 11.0,
and these files were downloaded if the index had no hashes in its links.
This also applies to legacy archives and files on version-specific index pages (#6969).
