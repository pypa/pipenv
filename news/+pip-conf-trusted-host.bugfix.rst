Match ``trusted-host`` entries from pip.conf against the index URL host exactly when deriving ``verify_ssl`` for a source.
The previous substring check also disabled SSL verification for a different host that merely contained the trusted name, such as ``private.repo.evil.example`` for ``trusted-host = private.repo``, or a URL carrying the name in its path or userinfo.
