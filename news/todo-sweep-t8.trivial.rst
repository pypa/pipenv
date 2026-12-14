Removed an outdated ``TODO`` marker in ``tasks/vendoring/__init__.py``.
The workaround around pypa/pip#5739 (``--only-binary requests_download``
for ``pip download --no-binary :all:``) is still required: the issue was
auto-closed without a fix and the underlying circular build-dependency
problem remains. The marker now cites the issue and recheck date.
