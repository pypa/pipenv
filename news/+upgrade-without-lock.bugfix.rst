``pipenv upgrade`` and ``pipenv update <package>`` now lock the whole Pipfile if there is no lock file yet.
They used to copy the other Pipfile entries into the new lock file unresolved, and ``pipenv sync`` could not install it.
