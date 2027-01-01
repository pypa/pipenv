The default ``pure-python`` resolver no longer locks a release that has only wheels for other platforms or Python versions and no sdist.
``pipenv sync`` could not install such a release. Dependencies are now read from a wheel that fits the current platform, if the release has one.
