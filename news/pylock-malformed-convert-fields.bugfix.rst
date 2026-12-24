Converting a malformed ``pylock.toml`` on the install/sync path now
rejects non-string package names, versions, markers and hash values,
a non-array ``wheels`` or ``packages``, and malformed top-level
``requires-python``, ``extras`` and group lists with a format error
naming the field, instead of crashing or writing values such as
``==1`` and ``sha256:1`` into the Pipfile.lock entry. A ``None``
package field counts as absent, as it does in validation.
