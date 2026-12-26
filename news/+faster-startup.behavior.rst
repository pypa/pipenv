Commands that do not use the network, such as ``pipenv run`` and ``pipenv --venv``, start about a fifth faster.
They no longer load ``urllib3``, ``distlib`` and Python's ``ssl``, ``http.client`` and ``xmlrpc`` modules (#7034).
