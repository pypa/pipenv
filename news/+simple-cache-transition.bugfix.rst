Avoid repeated cache warnings on the first upgrade after GH-7020.
Pipenv refreshes responses cached with different HTTP request headers
and still warns when it cannot decode cache metadata.
