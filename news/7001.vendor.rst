Pipenv now maintains the Pipfile and Pipfile.lock model classes in
``pipenv.utils.pipfile_models``. The classes are trimmed to what
Pipenv actually uses, and the upstream model package is no
longer vendored.
