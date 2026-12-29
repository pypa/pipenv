Reject wheels whose members or symlink targets escape the archive
root during ``inspect_distribution``, matching the sdist member
checks: ``..`` segments, absolute or drive-letter paths, and
backslash spellings no longer pass publish/build inspection.
