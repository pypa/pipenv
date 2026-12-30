``pipenv install --dev``, ``upgrade --dev`` and ``update --dev`` with a package name now resolve ``[dev-packages]`` against the versions locked for ``[packages]``, as ``pipenv lock`` does.
Before, the lock could get a development package that does not support the locked version of a shared dependency.
This also applies to custom categories, and to ``pipenv lock --categories`` and ``update --categories`` without ``packages``.
If nothing fits the locked versions, the command now fails and leaves the Pipfile and the lock as they were.
