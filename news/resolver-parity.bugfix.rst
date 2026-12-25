Fix resolver differences found by the parity suite in #7017.
The pure-Python resolver respects package index pins when selecting releases and hashes,
downloads artifacts that lack a digest, and aborts locking if it cannot hash them.
The pip resolver records hashes for direct local wheels.
Local Git dependencies now install non-editably unless explicitly marked editable.
