Classify source ``verify_ssl`` by the parsed URL scheme instead of a
case-sensitive substring check, so ``HTTPS://`` sources no longer gain a
``--trusted-host`` flag (disabling TLS verification) and plain-``http://``
sources whose path contains ``https://`` are no longer marked secure.
Mirror and PyPI URL detection are likewise scheme/host case-insensitive.
URLs with path parameters remain separate from the PyPI mirror (#7032).
