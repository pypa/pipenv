Requirements import now strips quotes around index arguments such as
``--index-url "https://example.com/simple/"``, matching pip's
``shlex`` tokenization, instead of registering a source whose URL
literally starts with a quote character.
