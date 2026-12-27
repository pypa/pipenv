Fixed ``cleanup_toml`` corrupting multiline string values in the Pipfile:
blank lines inside ``"""..."""`` / ``'''...'''`` values are no longer
collapsed, and a ``[``-led line inside such a value no longer gets a blank
line inserted before it, when pipenv rewrites the Pipfile.
