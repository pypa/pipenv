Keep the environment marker out of the revision and URL when ``pipenv install`` or ``pipenv upgrade`` is given a VCS direct reference,
such as ``pipenv install "six @ git+https://github.com/benjaminp/six.git@1.16.0 ; sys_platform == 'win32'"``.
The marker was added to the line a second time, and locking failed with ``Expected end of marker expression``.
