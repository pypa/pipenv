``pipenv build``/``publish`` artifact inspection now rejects members
whose NFC/NFD spellings collide on normalization-insensitive
filesystems, members Windows cannot create as spelled (reserved
device names such as ``CON``/``con.py``, and components ending in a
dot or space), and link members with an empty target.
