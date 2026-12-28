Reject wheels with multiple top-level ``.dist-info`` directories during
``pipenv build`` and ``pipenv publish``, even when only one contains
``METADATA`` (follow-up to #7090).
