Keep the local version and the marker
when a package such as ``torch==2.1.0+cu118`` is given on the command line.
Pipenv cut the requirement at the ``+``,
so it could lock and install another build of the same release.
