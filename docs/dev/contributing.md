# Contributing to Pipenv

If you're reading this, you're probably interested in contributing to Pipenv.
Thank you very much! Open source projects live-and-die based on the support
they receive from others, and the fact that you're even considering
contributing to the Pipenv project is _very_ generous of you.

This document lays out guidelines and advice for contributing to this project.
If you're thinking of contributing, please start by reading this document and
getting a feel for how contributing to this project works.

The guide is split into sections based on the type of contribution you're
thinking of making, with a section that covers general guidelines for all
contributors.

## General Guidelines

### Be Cordial

> **Be cordial or be on your way**. _—Kenneth Reitz_

Pipenv has one very important rule governing all forms of contribution,
including reporting bugs or requesting features. This golden rule is [be cordial or be on your way](https://kennethreitz.org/essays/2013/01/27/be-cordial-or-be-on-your-way)

**All contributions are welcome**, as long as
everyone involved is treated with respect.

### Get Early Feedback

If you are contributing, do not feel the need to sit on your contribution until
it is perfectly polished and complete. It helps everyone involved for you to
seek feedback as early as you possibly can. Submitting an early, unfinished
version of your contribution for feedback in no way prejudices your chances of
getting that contribution accepted, and can save you from putting a lot of work
into a contribution that is not suitable for the project.

### Contribution Suitability

Our project maintainers have the last word on whether or not a contribution is
suitable for Pipenv. All contributions will be considered carefully, but from
time to time, contributions will be rejected because they do not suit the
current goals or needs of the project.

If your contribution is rejected, don't despair! As long as you followed these
guidelines, you will have a much better chance of getting your next
contribution accepted.

## Questions

The GitHub issue tracker is for _bug reports_ and _feature requests_. Please do
not use it to ask questions about how to use Pipenv. These questions should
instead be directed to [Stack Overflow](https://stackoverflow.com/). Make sure that your question is tagged
with the `pipenv` tag when asking it on Stack Overflow, to ensure that it is
answered promptly and accurately.

## Code Contributions

### Steps for Submitting Code

When contributing code, you'll want to follow this checklist:

1. Fork the repository on GitHub.
2. Set up your [development environment](#development-setup)
3. Run the tests from [here](#run-the-tests) to confirm they all pass on your system. If they don't, you'll need to investigate why they fail. If you're unable to diagnose this yourself, raise it as a bug report by following the guidelines
   in this [document](#bug-reports).
4. Write tests that demonstrate your bug or feature. Ensure that they fail.
5. Make your change.
6. Run the entire test suite again, confirming that all tests pass _including the ones you just added_.
7. Send a GitHub Pull Request to the main repository's `main` branch. GitHub Pull Requests are the expected method of code collaboration on this project.

The following sub-sections go into more detail on some of the points above.

### Development Setup

The repository version of Pipenv must be installed over other global versions to resolve conflicts with the `pipenv` folder being implicitly added to `sys.path`.
See [pypa/pipenv#2557](https://github.com/pypa/pipenv/issues/2557) for more details.

Pipenv now uses pre-commit hooks similar to Pip in order to apply linting and
code formatting automatically! The build now also checks that these linting rules
have been applied to the code before running the tests.
The build will fail when linting changes are detected so be sure to sync dev requirements
and install the pre-commit hooks locally:

```bash
   $ python -m pip install -e ".[tests,dev]"
   $ pipenv install --dev
   $ pipenv run python -m pip install -e ".[tests,dev]"
   # This will configure running the pre-commit checks at start of each commit
   $ pre-commit install
   # Should you want to check the pre-commit configuration against all configured project files
   $ pre-commit run --all-files --verbose
```

Run `make lint` to check Python source and tests with Ruff.
Use `make format` to apply formatting and `ruff check --fix .` to apply safe lint fixes.
Ruff targets 90 columns and flags lines over 120 columns to allow for long
strings and URLs. Vendored code, test fixtures and artifacts are excluded.
Keep the Ruff version in the dev extra and the pre-commit hook in sync.

The pre-commit hooks include [mypy](https://mypy.readthedocs.io/), which type-checks
pipenv's own code (`pipenv/vendor/` and `pipenv/patched/` are excluded). Its
settings live under `[tool.mypy]` in `pyproject.toml`, so you can also run it
directly with `mypy`.

### Code Review

Contributions will not be merged until they have been code reviewed. You should
implement any code review feedback unless you strongly object to it. In the
event that you object to the code review feedback, you should make your case
clearly and calmly. If, after doing so, the feedback is judged to still apply,
you must either apply the feedback or withdraw your contribution.

### Package Index

To speed up testing, tests that rely on a package index for locking and
installing use a local server that contains vendored packages in the
`tests/pypi` directory. Each vendored package should have it's own folder
containing the necessary releases. When adding a release for a package, it is
easiest to use either the `.tar.gz` or universal wheels (ex: `py2.py3-none`). If
a `.tar.gz` or universal wheel is not available, add wheels for all available
architectures and platforms.

### Owned code vs. vendored code

Every Python file under `pipenv/` lives in exactly one of two states.
Knowing which state a file is in tells you who is allowed to edit it and
under what rules.

- **Owned** — everything under `pipenv/` *except* `pipenv/patched/` and
  `pipenv/vendor/`. This is project-owned code. Refactor freely. Project
  conventions, linting (`make lint`), and test coverage apply.
  There is no upstream to sync against and no expectation of doing so.
- **Vendored** — `pipenv/patched/` (patched copy of pip) and
  `pipenv/vendor/` (third-party packages). These trees are managed by
  the project's vendoring tooling. Do not hand-edit them; let the
  tooling re-sync from upstream. Updates land via `vendor:`-prefixed
  commits driven by that tooling, not by direct edits.

Pipenv shares pip's copies of `packaging` and `pyproject-hooks`. The pins in
`tasks/vendoring/pip-vendor.txt` override pip's bundled versions on each
`inv vendoring.update`. Run `inv vendoring.revendor-pip --latest packaging`
to update that pin and regenerate just the shared copy, its licenses and
pip's vendor manifest and CycloneDX inventory.
Run `inv vendoring.revendor-pip` to replay the pins.
Review and commit the pin and the generated changes together. Overrides
require a pure Python wheel with one matching import root and license files
in the wheel metadata. Check any upstream patches before adding a new pin.
The urllib3 security update preserves pip's changes with
`tasks/vendoring/patches/patched/overrides/urllib3.patch`, applied after
rewriting imports in the staged package.
For distlib, only Python modules included by pip are retained.
Check for new required modules when refreshing this pin.

**There is no third state.** Inlining upstream code into `pipenv/utils/`
(or anywhere else outside `pipenv/vendor/`) without owning it is
explicitly out of policy going forward.

The reason is hard-won: the "worst-of-both-worlds" middle state — code
that was copy-pasted from an upstream library years ago, never re-synced,
and silently drifted from the upstream while still being treated as
"someone else's code we shouldn't touch" — is exactly what the Initiative
B sweep spent five work units cleaning up. The pipenv project does not
have the maintainer capacity to chase upstream changes against inlined
copies that have already drifted. If a piece of upstream code is worth
keeping in-tree, either re-vendor it under `pipenv/vendor/` (so the
tooling tracks it) or adopt it (so the project owns it). Pick one.

**Exception: deliberate forks.** It is fine to keep a fork of an upstream
function in the owned tree when the fork has *intentionally* divergent
behaviour from the upstream version — but the fork must carry a
provenance docstring that names the upstream symbol it forked from and
spells out what divergence is intentional. Two examples shipped as part
of Initiative B's Wave 1c make good templates:

- `pipenv/utils/requirements.py` — `redact_netloc` and
  `redact_auth_from_url` are deliberate forks of
  `pip._internal.utils.misc.redact_netloc` /
  `redact_auth_from_url`. The divergence (env-var placeholders and
  standard SSH usernames are preserved instead of being rewritten to
  `****`) is documented inline.
- `pipenv/utils/requirementslib.py` — `unpack_url` and `get_http_url`
  are verbatim adoptions of `pip._internal.operations.prepare.unpack_url`
  and `get_http_url`. Their docstrings name the upstream symbol and
  flag the follow-up question of whether the patched-pip copies can be
  called directly instead.

When you add or substantially refactor a fork, follow the same
convention: a "Provenance:" paragraph in the docstring naming the
upstream symbol and the intentional divergence. A reader two years from
now should never have to guess whether a function is a stale copy or a
deliberate fork.

For the per-symbol audit that drove this policy, see
[`docs/dev/initiative-b-triage.md`](./initiative-b-triage.md).

## News Fragments (Changelog Entries)

Pipenv uses [towncrier](https://towncrier.readthedocs.io/) to manage its changelog.
Every pull request that changes user-visible behaviour should include a **news fragment**
so the change is captured in the next release's `CHANGELOG.md`.

### Creating a News Fragment

News fragments live in the `news/` directory. Create a file named:

```
news/<issue-number>.<type>.rst
```

Where `<type>` is one of:

| Type | Description | Appears in CHANGELOG? |
|------|-------------|----------------------|
| `feature` | New feature or improvement | Yes |
| `behavior` | Change to existing behavior | Yes |
| `bugfix` | Bug fix | Yes |
| `vendor` | Update to a vendored library | Yes |
| `doc` | Documentation-only improvement | Yes |
| `removal` | Deprecation or removal | Yes |
| `process` | Change to dev/CI process | Yes |
| `trivial` | Typo fix, refactor, or other minor change | **No** (not shown in CHANGELOG) |

For example, to document a bug fix for issue #1234:

```bash
$ echo "Fixed the frobnication logic when the widget is None." > news/1234.bugfix.rst
```

### Trivial Fragments

Use the `trivial` type for changes that do **not** warrant a user-facing changelog entry
(e.g. internal refactors, test-only changes, typo fixes in comments):

```bash
$ echo "." > news/1234.trivial.rst
```

```{note}
Trivial fragments **are** required by CI to confirm you have considered whether a
changelog entry is needed — but they are intentionally excluded from the generated
`CHANGELOG.md`. This is expected: `towncrier` collects them, deletes the files, and
silently omits them from the output. You do not need to add anything to the trivial
fragment's content; a single `.` is conventional.
```

### Generating the Changelog Locally

To preview what the next changelog section will look like:

```bash
$ towncrier build --draft --version 9999.0.0
```

This prints the draft changelog to stdout without modifying any files.

## Documentation Contributions

Documentation improvements are always welcome! The documentation files live in
the `docs/` directory of the codebase. They're written in
[MarkDown](https://www.markdownguide.org/), and use [Sphinx](http://sphinx-doc.org/index.html) to generate the full suite of
documentation.

Use a fresh Python 3.13 or newer virtual environment to build the docs.
From the repository root, run `python -m pip install -r docs/requirements.txt`
and then `make -C docs html`. Use Python 3.13 or newer when regenerating
the development locks so Pipenv resolves the documentation tools.

When contributing documentation, please do your best to follow the style of the
documentation files. This means a soft-limit of 79 characters wide in your text
files and a semi-formal, yet friendly and approachable, prose style.

When presenting Python code, use single-quoted strings (`'hello'` instead of
`"hello"`).

## Bug Reports

Bug reports are hugely important! They are recorded as [GitHub issues](https://github.com/pypa/pipenv/issues). Please
be aware of the following things when filing bug reports:

1. Avoid raising duplicate issues. _Please_ use the GitHub issue search feature
   to check whether your bug report or feature request has been mentioned in
   the past. Duplicate bug reports and feature requests are a huge maintenance
   burden on the limited resources of the project. If it is clear from your
   report that you would have struggled to find the original, that's okay, but
   if searching for a selection of words in your issue title would have found
   the duplicate then the issue will likely be closed extremely abruptly.

2. When filing bug reports about exceptions or tracebacks, please include the
   _complete_ traceback. Partial tracebacks, or just the exception text, are
   not helpful. Issues that do not contain complete tracebacks may be closed
   without warning.

3. Make sure you provide a suitable amount of information to work with. This
   means you should provide:

    - Guidance on **how to reproduce the issue**. Ideally, this should be a
      _small_ code sample that can be run immediately by the maintainers.
      Failing that, let us know what you're doing, how often it happens, what
      environment you're using, etc. Be thorough: it prevents us needing to ask
      further questions.

    - Tell us **what you expected to happen**. When we run your example code,
      what are we expecting to happen? What does "success" look like for your
      code?

    - Tell us **what actually happens**. It's not helpful for you to say "it
      doesn't work" or "it fails". Tell us _how_ it fails: do you get an
      exception? A hang? The packages installed seem incorrect?
      How was the actual result different from your expected result?

    - Tell us **what version of Pipenv you're using**, and
      **how you installed it**. Different versions of Pipenv behave
      differently and have different bugs, and some distributors of Pipenv
      ship patches on top of the code we supply.

If you do not provide all of these things, it will take us much longer to
fix your problem. If we ask you to clarify these and you never respond, we
will close your issue without fixing it.

## Run the tests

Tests are written in `pytest` style and can be run very simply:

```bash
 pytest
```

However many tests depend on running a private pypi server on localhost:8080.
This can be accomplished by using either the `run-tests.sh` or `run-tests.bat` scripts
which will start the `pypiserver` process ahead of invoking pytest.

You may also manually perform this step and then invoke pytest as you would normally. Example:

    # Linux or MacOS
    pipenv run pypi-server run -v --host=0.0.0.0 --port=8080 --hash-algo=sha256 --disable-fallback ./tests/pypi/ ./tests/fixtures &

    # Windows
    cmd /c start pipenv run pypi-server run -v --host=0.0.0.0 --port=8080 --hash-algo=sha256 --disable-fallback ./tests/pypi/ ./tests/fixtures

This will run all Pipenv tests, which can take awhile. To run a subset of the
tests, the standard pytest filters are available, such as:

-   provide a directory or file: `pytest tests/unit` or `pytest tests/unit/test_cmdparse.py`
-   provide a keyword expression: `pytest -k test_lock_editable_vcs_without_install`
-   provide a nodeid: `pytest tests/unit/test_cmdparse.py::test_parse`
-   provide a test marker: `pytest -m lock`

There are a few other ways of running the tests:

1. test scripts

The scripts for bash or windows: `run-tests.sh` and `run-tests.bat`

Note that, you override the default Python Pipenv will use with
PIPENV_PYTHON and the Python binary name with PYTHON in case it
is not called `python` on your system or in case you have many.
Here is an example how you can override both variables (you can
override just one too):

    $  PYTHON=python3.11 PIPENV_PYTHON=python3.15 run-tests.sh

You can also do:

$ PYTHON=/opt/python/python3.11/python3 run-tests.sh

If you need to change how pytest is invoked, see how to run the
test suite manually. The `run-tests.sh` script does the same
steps the Github CI workflow does, and as such it is recommended
you run it before you open a PR. Taking this second approach,
will allow you, for example, to run a single test case, or
`fail fast` if you need it.

2. Manually

This repeats the steps of the scripts above:

```console
$ git clone https://github.com/pypa/pipenv.git
$ cd pipenv
$ git submodule sync && git submodule update --init --recursive
$ python -m pip install -e ".[tests,dev]"
$ pipenv install --dev
$ pipenv run python -m pip install -e ".[tests,dev]"
$ pipenv run pytest [--any optional arguments to pytest]
```

The second options assumes you already have `pipenv` on your system.
And simply repeats all the steps in the script above.

Preferably, you should be running your tests in a Linux container
(or FreeBSD Jail or even VM). This will guarantee that you don't break
stuff, and that the tests run in a pristine environment.

Consider doing something like this:

    $ docker run --rm -v $(pwd):/usr/src -it python:3.11 bash
    # inside the container
    # adduser --disabled-password debian
    # su debian && cd /usr/src/
    # bash run-tests.sh

3. Using the Makefile:

The Makefile automates all the task as in the script. However, it allows
one more fine grained control on every step. For example:

    $ make ramdisk  # create a ram disk to preserve your SSDs life
    $ make ramdisk-virtualenv
    $ make test suite="-m not cli"  # run all tests but cli

or

    $ make tests parallel="" suite="tests/integration/test_cli.py::test_pipenv_check"

It is important that your environment is setup correctly, and
this may take some work, for example, on a specific Mac installation, the following
steps may be needed:

```bash
# Make sure the tests can access github
if [ "$SSH_AGENT_PID" = "" ]
then
    eval ``ssh-agent``
    ssh-add
fi

# Use unix like utilities, installed with brew,
# e.g. brew install coreutils
for d in /usr/local/opt/*/libexec/gnubin /usr/local/opt/python/libexec/bin
do
    [[ ":$PATH:" != *":$d:"* ]] && PATH="$d:${PATH}"
done

export PATH

# PIP_FIND_LINKS currently breaks test_uninstall.py
    unset PIP_FIND_LINKS
```

### Inspect unit test coverage

Open **Unit test line coverage** in the CI run summary for test counts,
covered and missed lines, and the change from the pull request's base commit.
The job runs the unit suite on Ubuntu with Python 3.12. It measures the proposed
merge and the base using the same coverage settings. The report is informational.
The separate resolver coverage gate still applies.

Download and extract the `unit-coverage-attempt-*` artifact and open
`html/index.html`. Select a file to see missed lines. The artifact also includes
`coverage.json` and `junit.xml`.
With the development environment, coverage.py 7.10.6 or later and pytest-cov 7 or later installed,
generate the same report locally from the repository root with
`pipenv run bash .github/unit-coverage.sh test-reports/unit-coverage`.

The report also counts child Python processes that unit tests start with the same interpreter,
even when the child runs in another directory.
Reports from before that change (#7187) did not count them.
Their totals are lower for the same tests, so do not compare them with newer ones.
Children that run in another virtual environment without coverage are not counted.
A process that is killed or replaced through `exec`, as `pipenv run` does on POSIX,
loses the lines it ran before that.

The report excludes `pipenv/vendor` and `pipenv/patched`.
Before removing uncovered code, check callers, integration tests and platform-specific paths.
A missed line can also point to a missing test.
