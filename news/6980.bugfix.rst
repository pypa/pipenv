Keep the version specifier, extras, markers, index and VCS source of a ``Pipfile`` entry
when ``pipenv upgrade <package>`` or ``pipenv update <package>`` names only the package.
The entry used to be replaced with ``"*"``.
