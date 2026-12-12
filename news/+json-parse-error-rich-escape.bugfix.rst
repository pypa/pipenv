Escape Rich markup in ``JSONParseError.show()`` so bracketed text or closing-tag-like sequences in ``pipdeptree`` output are displayed literally instead of being dropped or raising ``MarkupError``.
