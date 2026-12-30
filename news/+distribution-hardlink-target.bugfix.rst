Distribution inspection now rejects sdist hard links that do not resolve
to an earlier regular file using exact path spelling, including intermediate
links (PR #7141).
