"""The ``Sources`` subsystem of :class:`pipenv.project.Project`.

This module is the first of the Initiative D extractions: the
``Sources``-classified methods on ``pipenv.project.Project`` have been
relocated into a dedicated ``Sources`` class accessed via the
``@cached_property`` ``Project.sources``. ``Sources`` holds a reference
back to the owning ``Project`` for two reasons:

1. Reading sources requires read access to ``project.pipfile.parsed``
   (and, for the ``all`` property, ``project.lockfile.content``).
2. The single writer in this subsystem
   (:meth:`Sources.add_index_to_pipfile`) needs to call
   ``project.pipfile.write_toml`` so that the Pipfile cache is invalidated
   correctly.

Behaviour is preserved verbatim from the previous in-``Project``
implementation; this is a relocation, not a rewrite. See
``docs/dev/initiative-d-inventory.md`` for the full T_D.1 inventory
that motivated the cluster boundary.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
from random import randint
from urllib import parse
from urllib.parse import urljoin

from pipenv.exceptions import ResolutionFailure
from pipenv.patched.pip._internal.exceptions import PipError
from pipenv.patched.pip._internal.models.link import Link
from pipenv.patched.pip._internal.utils.filetypes import ARCHIVE_EXTENSIONS
from pipenv.patched.pip._internal.utils.hashes import FAVORITE_HASH
from pipenv.patched.pip._internal.utils.misc import splitext
from pipenv.patched.pip._vendor.packaging.utils import (
    parse_sdist_filename,
    parse_wheel_filename,
)
from pipenv.patched.pip._vendor.packaging.version import VERSION_PATTERN, Version
from pipenv.utils import err
from pipenv.utils.dependencies import clean_pkg_version, pep423_name
from pipenv.utils.fileutils import iter_file_chunks
from pipenv.utils.internet import (
    PackageIndexHTMLParser,
    get_requests_session,
    get_url_name,
    is_pypi_url,
    is_valid_url,
    url_scheme,
)
from pipenv.utils.shell import expand_url_credentials, safe_expandvars
from pipenv.vendor import tomlkit


class SourceNotFound(KeyError):
    """Raised by :meth:`Sources.get_source` when no source matches.

    Subclasses :class:`KeyError` so ``except KeyError`` catches it.
    """


class Sources:
    """Indexes / [[source]] subsystem of :class:`Project`.

    Constructed with a back-reference to its owning ``Project``. Caches
    nothing of its own beyond the URL→session map on the project's
    ``sessions`` dict (kept on ``Project`` so that future per-subsystem
    refactors can move it together with this class).
    """

    def __init__(self, project):
        self._project = project

    # --- requests-session caching ---------------------------------------

    def get_requests_session_for_source(self, source):
        project = self._project
        if not (source and source.get("name")):
            return None
        if project.sessions.get(source["name"]):
            session = project.sessions[source["name"]]
        else:
            session = get_requests_session(
                project.s.PIPENV_MAX_RETRIES,
                source.get("verify_ssl", True),
                cache_dir=project.s.PIPENV_CACHE_DIR,
                source=source.get("url"),
            )
            project.sessions[source["name"]] = session
        return session

    # --- hashing from indexes -------------------------------------------

    @staticmethod
    def _prepend_hash_types(checksums, hash_type):
        cleaned_checksums = set()
        for checksum in checksums:
            if not checksum:
                continue
            if not checksum.startswith(f"{hash_type}:"):
                checksum = f"{hash_type}:{checksum}"
            cleaned_checksums.add(checksum)
        return sorted(cleaned_checksums)

    @staticmethod
    def hash_artifact(session, url):
        """Stream a hashless artifact using the same diagnostics as the pip backend."""
        return Sources._get_file_hash(session, Link(url))

    @staticmethod
    def _get_file_hash(session, link):
        h = hashlib.new(FAVORITE_HASH)
        err.print(f"Downloading file {link.filename} to obtain hash...", markup=False)
        try:
            for chunk in iter_file_chunks(link, session):
                h.update(chunk)
        except (OSError, PipError, ValueError) as exc:
            # Requests errors inherit OSError. Their messages may contain credentials.
            response = getattr(exc, "response", None)
            cause = (
                f"HTTP {response.status_code}"
                if response is not None
                else type(exc).__name__
            )
            raise ResolutionFailure(f"Cannot hash {link.filename} ({cause}).") from None
        return f"{h.name}:{h.hexdigest()}"

    def get_hash_from_link(self, session, link):
        if link.hash and link.hash_name == FAVORITE_HASH:
            return f"{link.hash_name}:{link.hash}"
        return self._get_file_hash(session, link)

    def get_hashes_from_pypi(self, ireq, source):
        from pipenv.patched.pip._vendor.requests.exceptions import RequestException

        project = self._project
        pkg_url = f"https://pypi.org/pypi/{ireq.name}/json"
        session = self.get_requests_session_for_source(source)
        if not session:
            return None
        try:
            collected_hashes = set()
            # Grab the hashes from the new warehouse API.
            r = session.get(pkg_url, timeout=project.s.PIPENV_REQUESTS_TIMEOUT)
            api_releases = r.json()["releases"]
            cleaned_releases = {}
            for api_version, api_info in api_releases.items():
                api_version = clean_pkg_version(api_version)
                cleaned_releases[api_version] = api_info
            version = ""
            if ireq.specifier:
                spec = next(iter(s for s in ireq.specifier), None)
                if spec:
                    version = spec.version
            for release in cleaned_releases[version]:
                collected_hashes.add(release["digests"][FAVORITE_HASH])
            return self._prepend_hash_types(collected_hashes, FAVORITE_HASH)
        except (ValueError, KeyError, RequestException, PipError):
            return None

    @staticmethod
    def _is_link_of_version(url, specifier):
        """Check whether an index link belongs to the pinned version.

        ``url`` links to a file or, with a trailing slash, to the page of a
        version.
        """
        path = parse.unquote(parse.urlparse(url).path)
        name = path.rstrip("/").rpartition("/")[2]
        try:
            if path.endswith("/"):
                link_version = Version(name)
            elif name.endswith(".whl"):
                link_version = parse_wheel_filename(name)[1]
            else:
                link_version = parse_sdist_filename(name)[1]
        except ValueError:
            if path.endswith("/"):
                return False
            # Legacy archives can have a platform suffix before the extension,
            # e.g. pkg-1.0.linux-x86_64.tar.bz2. Match a complete version in
            # the filename, never a directory, query parameter or hash.
            stem, ext = splitext(name)
            match = re.search(
                rf"-(?P<version>{VERSION_PATTERN})(?=\.|$)",
                stem if ext.lower() in ARCHIVE_EXTENSIONS else name,
                re.VERBOSE | re.IGNORECASE,
            )
            if not match:
                return False
            link_version = Version(match["version"])
        return specifier.contains(link_version, prereleases=True)

    def get_hashes_from_remote_index_urls(self, ireq, source, *, fallback=None):
        project = self._project
        normalized_name = pep423_name(ireq.name)
        url_name = normalized_name.replace(".", "-")
        pkg_url = f"{source['url']}/{url_name}/"
        session = self.get_requests_session_for_source(source)
        if not session:
            return None

        try:
            collected_hashes = set()
            response = session.get(pkg_url, timeout=project.s.PIPENV_REQUESTS_TIMEOUT)
            parser = PackageIndexHTMLParser()
            parser.feed(response.text)
            hrefs = parser.urls

            def collect_file_hash(base_url, href):
                parsed = parse.urlparse(href)
                if parsed.path.endswith("/") or not self._is_link_of_version(
                    href, ireq.specifier
                ):
                    return
                hashes = parse.parse_qs(parsed.fragment).get(FAVORITE_HASH)
                if hashes:
                    collected_hashes.add(hashes[0])
                else:
                    link = Link(urljoin(base_url, href))
                    try:
                        file_hash = self._get_file_hash(session, link)
                    except ResolutionFailure:
                        # Keep the other artifacts, but never return an incomplete set.
                        file_hash = fallback(link) if fallback else None
                        if not file_hash:
                            raise
                    collected_hashes.add(file_hash)

            for package_url in hrefs:
                if not parse.urlparse(package_url).path.endswith("/"):
                    collect_file_hash(pkg_url, package_url)
                    continue
                if not self._is_link_of_version(package_url, ireq.specifier):
                    continue
                version_url = urljoin(pkg_url, package_url)
                version_response = session.get(
                    version_url, timeout=project.s.PIPENV_REQUESTS_TIMEOUT
                )
                version_parser = PackageIndexHTMLParser()
                version_parser.feed(version_response.text)
                for href in version_parser.urls:
                    collect_file_hash(version_url, href)

            return self._prepend_hash_types(collected_hashes, FAVORITE_HASH)

        except (OSError, PipError, ValueError):
            # An unavailable index can still fall back to the finder. Artifact
            # failures propagate separately as ResolutionFailure.
            return None

    # --- source list accessors ------------------------------------------

    @classmethod
    def populate_source(cls, source):
        """Derive missing values of source from the existing fields."""
        # Only URL parameter is mandatory, let the KeyError be thrown.
        if "name" not in source:
            source["name"] = get_url_name(source["url"])
        if "verify_ssl" not in source:
            source["verify_ssl"] = url_scheme(source["url"]) == "https"
        if not isinstance(source["verify_ssl"], bool):
            source["verify_ssl"] = str(source["verify_ssl"]).lower() == "true"
        return source

    def pipfile_sources(self, expand_vars=True, *, apply_mirror=True):
        project = self._project
        mirror = os.environ.get("PIPENV_PYPI_MIRROR") if apply_mirror else None
        if project.pipfile.is_empty or "source" not in project.pipfile.parsed:
            source = project.default_source.copy()
            if mirror:
                source["url"] = mirror
            return [source]
        # Expand environment variables in the source URLs.
        # For the "url" field we use expand_url_credentials() which URL-encodes
        # the expanded credential values so that passwords with special characters
        # (e.g. '@', ':', '%') produce a valid URL (#4868).
        sources = [
            {
                k: (
                    (expand_url_credentials(v) if k == "url" else safe_expandvars(v))
                    if expand_vars
                    else v
                )
                for k, v in source.items()
            }
            for source in project.pipfile.parsed["source"]
        ]
        for source in sources:
            if mirror and is_pypi_url(source.get("url")):
                source["url"] = mirror
        return sources

    def get_default_index(self):
        return self.populate_source(self.pipfile_sources()[0])

    def get_index_by_name(self, index_name):
        for source in self.pipfile_sources():
            if source.get("name") == index_name:
                return source
        return None

    @property
    def all(self):
        """The active source list.

        Prefers the lockfile's ``_meta.sources`` if a lockfile exists
        (so resolves use the locked-in source set), otherwise falls back
        to the Pipfile's ``[[source]]`` tables.

        This is the data-bearing accessor that replaces the old
        ``Project.sources`` property.
        """
        project = self._project
        if project.lockfile.any_exists and hasattr(project.lockfile.content, "keys"):
            meta_ = project.lockfile.content.get("_meta", {})
            sources_ = meta_.get("sources")
            if sources_:
                return sources_
        # Lockfile absent OR present-but-empty-meta — fall back to the
        # Pipfile's [[source]] tables so callers (default/index_urls/
        # get_source) always see a list, never None.
        return self.pipfile_sources()

    @property
    def default(self):
        """First entry of :attr:`all` — replaces ``Project.sources_default``."""
        return self.all[0]

    @property
    def index_urls(self):
        return [src.get("url") for src in self.all]

    def find_source(self, source):
        """
        Given a source, find it.

        source can be a url or an index name.
        """
        if not is_valid_url(source):
            try:
                source = self.get_source(name=source)
            except SourceNotFound:
                source = self.get_source(url=source)
        else:
            source = self.get_source(url=source)
        return source

    def get_source(self, name=None, url=None, refresh=False):
        from pipenv.utils.internet import is_url_equal

        def find_source(sources, name=None, url=None):
            source = None
            if name:
                source = next(
                    iter(s for s in sources if "name" in s and s["name"] == name),
                    None,
                )
            elif url:
                source = next(
                    iter(
                        s
                        for s in sources
                        if "url" in s and is_url_equal(url, s.get("url", ""))
                    ),
                    None,
                )
            if source is not None:
                return source
            return None

        sources = (self.all, self.pipfile_sources())
        if refresh:
            sources = reversed(sources)
        found = None
        for _src in sources:
            _result = find_source(_src, name=name, url=url)
            if _result is not None:
                found = _result
                break
        target = next(iter(t for t in (name, url) if t is not None))
        if found is None:
            raise SourceNotFound(target)
        return found

    def src_name_from_url(self, index_url):
        parsed = parse.urlsplit(index_url)
        # Derive the name from the hostname alone: the netloc also
        # carries any userinfo, and the generated name is written to
        # the Pipfile and the lockfile, so credentials embedded in the
        # index URL must never reach it. ``hostname`` also lower-cases
        # the host and strips the port and IPv6 brackets.
        hostname = parsed.hostname
        if hostname:
            # A trailing root dot names the same host, not a label.
            hostname = hostname.rstrip(".")
            try:
                port = parsed.port
            except ValueError:
                port = None
            if ":" in hostname or hostname.replace(".", "").isdigit():
                # IP literal: keep every octet/group, there is no TLD
                # label to drop.
                name = hostname.replace(".", "").replace(":", "")
            elif "." in hostname:
                # Hostname/TLD split (e.g. "pypi.org" -> "pypi").
                name = hostname.rpartition(".")[0].replace(".", "")
            else:
                name = hostname
            default_port = {"http": 80, "https": 443}.get(parsed.scheme)
            if port is not None and port != default_port:
                name = f"{name}{port}"
        elif parsed.scheme == "file":
            # file:// URLs have no netloc; derive a name from the last
            # path segment instead so we don't end up with an empty
            # (and non-unique) source name. Skip the hostname/TLD split
            # above entirely here - applying it to a path basename
            # mis-splits a dotted directory name (e.g. "index.v1" ->
            # "index", losing uniqueness) and produces an empty name
            # outright for a dotfile basename (e.g. ".index" -> "").
            name = os.path.basename(parsed.path.rstrip("/")) or "local"
        else:
            name = "index"
        src_name = name.replace(".", "").replace(":", "")
        try:
            self.get_source(name=src_name)
        except SourceNotFound:
            name = src_name
        else:
            name = f"{src_name}-{randint(1, 1000)}"
        return name

    def add_index_to_pipfile(self, index, verify_ssl=True):
        """
        Adds a given index to the Pipfile if it doesn't already exist.
        Returns the source name regardless of whether it was newly added or already existed.

        Raises PipenvUsageError if the index is not a valid URL and doesn't exist
        as a named source in the Pipfile.
        """
        from pipenv.exceptions import PipenvUsageError

        project = self._project
        # Read and append Pipfile.
        p = project.pipfile.parsed
        source = None

        # Try to find existing source by URL or name
        try:
            source = self.get_source(url=index)
        except SourceNotFound:
            with contextlib.suppress(SourceNotFound):
                source = self.get_source(name=index)

        # If we found an existing source with a name, return it
        if source is not None and source.get("name"):
            return source["name"]

        # Check if the URL already exists in any source
        if "source" in p:
            for existing_source in p["source"]:
                if existing_source.get("url") == index:
                    return existing_source.get("name")

        # If we reach here, the source doesn't exist - validate it's a valid URL
        if not is_valid_url(index):
            available_sources = ", ".join(
                f"'{s.get('name')}'" for s in self.all if s.get("name")
            )
            raise PipenvUsageError(
                f"Index '{index}' was not found in Pipfile sources and is not a valid URL.\n"
                f"Available sources: {available_sources or 'none'}\n"
                f"Hint: Use a valid URL or add the index to your Pipfile [[source]] section."
            )

        # Create and add the new source
        source = {
            "url": index,
            "verify_ssl": verify_ssl,
            "name": self.src_name_from_url(index),
        }

        # Add the source to the group
        if "source" not in p:
            p["source"] = [tomlkit.item(source)]
        else:
            p["source"].append(tomlkit.item(source))

        # Write Pipfile (and invalidate parsed-pipfile cache via project).
        project.pipfile.write_toml(p)
        return source["name"]
