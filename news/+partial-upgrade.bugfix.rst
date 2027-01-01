Named installs and upgrades now keep shared dependencies compatible with
other packages in the same category (see #6281).
Pipenv tries to retain both direct and transitive pins and reports other
pins that change when resolving the category together.
