Escape dynamic text in exception messages before Rich rendering,
so extras brackets such as ``requests[security]`` survive error output
and closing-tag shapes in resolver output no longer raise ``MarkupError``
inside the error handler.
