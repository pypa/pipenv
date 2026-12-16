``pipenv/utils/pipfile.py`` no longer injects the default ``[[source]]``
table by string-splicing TOML source text into the file contents. The
default source is now inserted as a tomlkit AST node at the top of the
parsed document (with a plain re-serialize/re-parse round-trip to normalize
key order), replacing the fragile ``DEFAULT_SOURCE_TOML + content`` splice.
Files with a missing ``[[source]]`` table — with or without leading blank
lines, and files using a plural ``[[sources]]`` table — load exactly as
before; files that already conform are byte-for-byte untouched.
