Derive the generated source name for a new index from the URL hostname alone.
The previous netloc-based derivation embedded any userinfo from the index URL in the name, so credentials such as ``https://user:password@private.example.com/simple`` were written into the Pipfile and lockfile as part of the source name.
