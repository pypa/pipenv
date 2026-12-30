``pipenv upgrade`` without package names now locks a package again when its path, file or index in the Pipfile has changed, or when it no longer comes from a repository, path or file.
Before, the lock kept the old source under the hash of the new Pipfile, so ``pipenv verify`` reported it as up to date.
This includes a transitive dependency added to the Pipfile with an explicit non-default index.
