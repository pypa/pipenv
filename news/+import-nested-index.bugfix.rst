``pipenv install -r`` now reads ``-i``, ``--extra-index-url`` and ``--trusted-host`` from the files a requirements file includes with ``-r`` or ``-c``.
Those options used to be ignored, so packages from a private index declared in an included file were not found.
Index options must still appear on their own lines, separate from include directives (#7115).
