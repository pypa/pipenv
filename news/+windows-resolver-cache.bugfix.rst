On Windows, the pure-Python resolver can now cache package indexes and wheel
metadata under long paths without reporting that a package has no candidates.
``pipenv --clear`` removes these files too, while still protecting the home,
working and project directories even on long paths.
