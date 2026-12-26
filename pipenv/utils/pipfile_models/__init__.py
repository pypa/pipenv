"""Pipenv's Pipfile and Pipfile.lock model classes.

Adapted from an MIT-licensed upstream package that implemented the same
job for pip; see LICENSE in this package for the copyright and permission
notice. This copy is trimmed to what Pipenv actually uses: the validation
schema for ``Pipfile`` and ``Pipfile.lock``, the lockfile writer, and the
TOML payload helpers. Everything else (the CLI entry point, the packaging
metadata, the sample projects) is gone.
"""

import collections.abc as collections_abc
import hashlib
import json
import numbers
import os
import re as _re
from typing import ClassVar

from pipenv.vendor import tomlkit

PIPFILE_SPEC_CURRENT = 6

DEFAULT_SOURCE_TOML = """\
[[source]]
name = "pypi"
url = "https://pypi.org/simple"
verify_ssl = true
"""


class DataValidationError(ValueError):
    pass


class DataModel:
    __hash__ = None  # type: ignore[assignment]

    def __init__(self, data):
        self.validate(data)
        self._data = data

    def __repr__(self):
        return f"{type(self).__name__}({self._data!r})"

    def __eq__(self, other):
        if not isinstance(other, type(self)):
            raise TypeError(
                f"cannot compare {type(self).__name__!r} with {type(other).__name__!r}"
            )
        return self._data == other._data

    def __getitem__(self, key):
        return self._data[key]

    def __setitem__(self, key, value):
        self._data[key] = value

    def __delitem__(self, key):
        del self._data[key]

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    @classmethod
    def validate(cls, data):
        for k, v in cls.__SCHEMA__.items():
            if k not in data:
                raise DataValidationError(f"Missing required field: {k}")
            if not isinstance(data[k], v):
                raise DataValidationError(f"Invalid type for field {k}: {type(data[k])}")

        if hasattr(cls, "__OPTIONAL__"):
            for k, v in cls.__OPTIONAL__.items():
                if k in data and not isinstance(data[k], v):
                    raise DataValidationError(
                        f"Invalid type for field {k}: {type(data[k])}"
                    )


class DataModelCollection(DataModel):
    """A homogeneous collection of data views.

    Subclasses assign ``item_class``; items are coerced on access.
    """

    item_class: ClassVar[type["DataModel"] | None] = None

    def __repr__(self):
        return f"{type(self).__name__}({self._data!r})"

    def __len__(self):
        return len(self._data)

    def __getitem__(self, key):
        return self.item_class(self._data[key])

    def __setitem__(self, key, value):
        if isinstance(value, DataModel):
            value = value._data
        self._data[key] = value

    def __delitem__(self, key):
        del self._data[key]


class DataModelSequence(DataModelCollection):
    """A sequence of data views. Each entry is an instance of ``item_class``."""

    @classmethod
    def validate(cls, data):
        for d in data:
            cls.item_class.validate(d)

    def __iter__(self):
        return (self.item_class(d) for d in self._data)

    def __getitem__(self, key):
        if isinstance(key, slice):
            return type(self)(self._data[key])
        return super().__getitem__(key)

    def append(self, value):
        if isinstance(value, DataModel):
            value = value._data
        self._data.append(value)


class DataModelMapping(DataModelCollection):
    """A mapping of data views, keyed by primitive values."""

    @classmethod
    def validate(cls, data):
        for d in data.values():
            cls.item_class.validate(d)

    def __iter__(self):
        return iter(self._data)

    def keys(self):
        return self._data.keys()

    def values(self):
        return [self[k] for k in self._data]

    def items(self):
        return [(k, self[k]) for k in self._data]


class Hash(DataModel):
    """A hash digest (used for the lockfile ``_meta.hash`` block)."""

    __hash__ = None  # type: ignore[assignment]

    __SCHEMA__: ClassVar[dict] = {}

    __OPTIONAL__ = {
        "name": str,
        "md5": str,
        "sha256": str,
        "digest": str,
    }

    def __init__(self, data):
        super().__init__(data)
        if "name" in data:
            self.name = data["name"]
            try:
                self.digest = data["digest"]
            except KeyError:
                self.digest = data["value"]
        elif "md5" in data:
            self.name = "md5"
            self.digest = data["md5"]
        elif "sha256" in data:
            self.name = "sha256"
            self.digest = data["sha256"]

    @classmethod
    def from_hash(cls, ins):
        """Build a ``Hash`` from a ``hashlib`` result object."""
        return cls(data={ins.name: ins.hexdigest()})

    @property
    def value(self):
        return self.digest

    def __eq__(self, other):
        if not isinstance(other, Hash):
            raise TypeError(f"cannot compare Hash with {type(other).__name__!r}")
        return self._data == other._data


# All recognized keys for a Pipfile package entry (dict form). Any key not
# in this set triggers a validation error so that typos like ``commit = "…"``
# (should be ``ref``) are caught early.
KNOWN_PACKAGE_KEYS = frozenset(
    {
        # VCS back-ends
        "git",
        "svn",
        "hg",
        "bzr",
        # VCS ref / sub-directory
        "ref",
        "subdirectory",
        # Package metadata
        "name",
        "version",
        "extras",
        "editable",
        "markers",
        "os_markers",
        "hashes",
        "index",
        "no_binary",
        "pip_args",
        # Pipenv resolver control
        "skip_resolver",
        # Path / file source
        "path",
        "file",
        # PEP 508 environment-marker short-hands (also accepted as top-level keys)
        "os_name",
        "sys_platform",
        "platform_machine",
        "platform_python_implementation",
        "platform_release",
        "platform_system",
        "platform_version",
        "python_version",
        "python_full_version",
        "implementation_name",
        "implementation_version",
    }
)


class PackageSpecfiers(DataModel):
    __SCHEMA__: ClassVar[dict] = {}
    __OPTIONAL__ = {
        "editable": bool,
        "version": str,
        "extras": list,
        "pip_args": list,
    }

    @classmethod
    def validate(cls, data):
        super().validate(data)
        # Reject unrecognized keys so that typos are caught early
        # (e.g. ``commit`` instead of ``ref``).
        if isinstance(data, dict):
            unknown = set(data.keys()) - KNOWN_PACKAGE_KEYS
            if unknown:
                raise DataValidationError(
                    f"Unrecognized Pipfile option(s): {', '.join(sorted(unknown))}. "
                    "Valid options include: version, extras, editable, markers, "
                    "ref, git, svn, hg, bzr, path, file, index, subdirectory, "
                    "pip_args, hashes, no_binary, skip_resolver, and PEP 508 marker keys."
                )


class Package(DataModel):
    """A package requirement specified in a Pipfile.

    This is the base class of variants appearing in either `[packages]` or
    `[dev-packages]` sections of a Pipfile.
    """

    __OPTIONAL__ = {
        "PackageSpecfiers": (str, dict),
    }

    @classmethod
    def validate(cls, data):
        if isinstance(data, (str, tomlkit.items.Float, tomlkit.items.Integer)):
            return
        if isinstance(data, dict):
            PackageSpecfiers.validate(data)
        else:
            raise DataValidationError(f"invalid type for package data: {type(data)}")

    def __getattr__(self, key):
        if isinstance(self._data, (str, tomlkit.items.Float, tomlkit.items.Integer)):
            if key == "version":
                return self._data
            raise AttributeError(key)
        try:
            return self._data[key]
        except KeyError:
            pass
        raise AttributeError(key)

    def __setattr__(self, key, value):
        if key == "_data":
            super().__setattr__(key, value)
        elif key == "version" and isinstance(self._data, str):
            self._data = value
        else:
            self._data[key] = value


class Source(DataModel):
    """Information on a "simple" Python package index.

    ``verify_ssl`` is optional. It is meaningless for non-HTTP(S) sources
    (e.g. a local ``file://`` index), so those are not required to specify it.
    """

    __SCHEMA__: ClassVar[dict] = {
        "name": str,
        "url": str,
    }
    __OPTIONAL__ = {
        "verify_ssl": bool,
    }

    @property
    def name(self):
        return self._data["name"]

    @name.setter
    def name(self, value):
        self._data["name"] = value

    @property
    def url(self):
        return self._data["url"]

    @url.setter
    def url(self, value):
        self._data["url"] = value

    @property
    def verify_ssl(self):
        return self._data.get("verify_ssl")

    @verify_ssl.setter
    def verify_ssl(self, value):
        self._data["verify_ssl"] = value

    @property
    def url_expanded(self):
        return os.path.expandvars(self._data["url"])


class PackageCollection(DataModelMapping):
    item_class = Package


class SourceCollection(DataModelSequence):
    item_class = Source


class Requires(DataModel):
    """Representation of the `[requires]` section in a Pipfile."""

    __SCHEMA__: ClassVar[dict] = {}

    __OPTIONAL__ = {
        "python_version": str,
        "python_full_version": str,
    }

    @property
    def python_version(self):
        try:
            return self._data["python_version"]
        except KeyError:
            raise AttributeError("python_version") from None

    @property
    def python_full_version(self):
        try:
            return self._data["python_full_version"]
        except KeyError:
            raise AttributeError("python_full_version") from None


class Pipenv(DataModel):
    """Represent the [pipenv] section in the Pipfile."""

    __SCHEMA__: ClassVar[dict] = {}
    __OPTIONAL__ = {
        "allow_prereleases": bool,
    }

    @classmethod
    def validate(cls, data):
        super().validate(data)
        if "cool-down-period" in data:
            value = data["cool-down-period"]
            if not isinstance(value, str) or not _re.match(r"^(\d+)d$", value):
                raise DataValidationError(
                    f"Invalid cool-down-period {value!r}: expected format '<int>d' (e.g. '30d')"
                )


PIPFILE_SECTIONS = {
    "source": SourceCollection,
    "packages": PackageCollection,
    "dev-packages": PackageCollection,
    "requires": Requires,
    "pipenv": Pipenv,
}


# These sections are reserved even when they have no model wrapper.
RESERVED_SECTIONS = frozenset(PIPFILE_SECTIONS) | {"scripts", "pipfile"}
HASH_EXCLUDED_SECTIONS = RESERVED_SECTIONS | {"default", "develop"}


class Pipfile(DataModel):
    """Representation of a Pipfile."""

    __SCHEMA__: ClassVar[dict] = {}

    @classmethod
    def validate(cls, data):
        # NOTE: validation is intentionally section-scoped. Cerberus-style
        # full-document validation breaks TOML Kit's inline table handling,
        # and the spec has no nested non-inlined tables, so validating at
        # the section level is sufficient.
        for key, klass in PIPFILE_SECTIONS.items():
            if key not in data:
                continue
            klass.validate(data[key])

        # Validate the original script forms without parsing commands here.
        for script in data.get("scripts", {}).values():
            if not script:
                raise DataValidationError("Script cannot be empty")
            if not isinstance(script, (str, list, dict)):
                raise DataValidationError(f"Invalid type for script: {type(script)}")

        for category in set(data) - RESERVED_SECTIONS:
            PackageCollection.validate(data[category])

    @classmethod
    def load(cls, f, encoding=None):
        content = f.read()
        if encoding is not None:
            content = content.decode(encoding)
        data = tomlkit.loads(content)
        if "source" not in data:
            # There is no good way to prepend a section to an existing
            # TOML document, but there's no good way to copy
            # non-structural content from one TOML document to another
            # either. Modify the TOML content directly, and load the new
            # in-memory document.
            sep = "" if content.startswith("\n") else "\n"
            content = DEFAULT_SOURCE_TOML + sep + content
        data = tomlkit.loads(content)
        return cls(data)

    def __getitem__(self, key):
        value = self._data[key]
        try:
            return PIPFILE_SECTIONS[key](value)
        except KeyError:
            return value

    def __setitem__(self, key, value):
        if isinstance(value, DataModel):
            self._data[key] = value._data
        else:
            self._data[key] = value

    def get_hash(self):
        data = {
            "_meta": {
                "sources": self._data["source"],
                "requires": self._data.get("requires", {}),
            },
            "default": self._data.get("packages", {}),
            "develop": self._data.get("dev-packages", {}),
        }
        for category, values in self._data.items():
            if category in HASH_EXCLUDED_SECTIONS:
                continue
            data[category] = values
        content = json.dumps(data, sort_keys=True, separators=(",", ":"))
        if isinstance(content, str):
            content = content.encode("utf-8")
        return Hash.from_hash(hashlib.sha256(content))

    def dump(self, f, encoding=None):
        content = tomlkit.dumps(self._data)
        if encoding is not None:
            content = content.encode(encoding)
        f.write(content)

    @property
    def sources(self):
        try:
            return self["source"]
        except KeyError:
            raise AttributeError("sources") from None

    @sources.setter
    def sources(self, value):
        self["source"] = value

    @property
    def source(self):
        try:
            return self["source"]
        except KeyError:
            raise AttributeError("source") from None

    @source.setter
    def source(self, value):
        self["source"] = value

    @property
    def packages(self):
        try:
            return self["packages"]
        except KeyError:
            raise AttributeError("packages") from None

    @packages.setter
    def packages(self, value):
        self["packages"] = value

    @property
    def dev_packages(self):
        try:
            return self["dev-packages"]
        except KeyError:
            raise AttributeError("dev-packages") from None

    @dev_packages.setter
    def dev_packages(self, value):
        self["dev-packages"] = value

    @property
    def requires(self):
        try:
            return self["requires"]
        except KeyError:
            raise AttributeError("requires") from None

    @requires.setter
    def requires(self, value):
        self["requires"] = value


META_SECTIONS = {
    "hash": Hash,
    "requires": Requires,
    "sources": SourceCollection,
}


class Meta(DataModel):
    """Representation of the `_meta` section in a Pipfile.lock."""

    @classmethod
    def validate(cls, data):
        for key, klass in META_SECTIONS.items():
            klass.validate(data[key])


class Lockfile(DataModel):
    """Representation of a Pipfile.lock."""

    @classmethod
    def validate(cls, data):
        for key, value in data.items():
            if key == "_meta":
                Meta.validate(value)
            else:
                PackageCollection.validate(value)

    @classmethod
    def load(cls, f, encoding=None):
        if encoding is None:
            data = json.load(f)
        else:
            data = json.loads(f.read().decode(encoding))
        return cls(data)

    @classmethod
    def with_meta_from(cls, pipfile, categories=None):
        data = {
            "_meta": {
                "hash": _copy_jsonsafe(pipfile.get_hash()._data),
                "pipfile-spec": PIPFILE_SPEC_CURRENT,
                "requires": _copy_jsonsafe(pipfile._data.get("requires", {})),
                "sources": _copy_jsonsafe(pipfile.sources._data),
            },
        }
        if categories is None:
            data["default"] = _copy_jsonsafe(pipfile._data.get("packages", {}))
            data["develop"] = _copy_jsonsafe(pipfile._data.get("dev-packages", {}))
        else:
            for category in categories:
                if category in ("default", "packages"):
                    data["default"] = _copy_jsonsafe(pipfile._data.get("packages", {}))
                elif category in ("develop", "dev-packages"):
                    data["develop"] = _copy_jsonsafe(
                        pipfile._data.get("dev-packages", {})
                    )
                else:
                    data[category] = _copy_jsonsafe(pipfile._data.get(category, {}))
        if "default" not in data:
            data["default"] = {}
        if "develop" not in data:
            data["develop"] = {}
        return cls(data)

    def __getitem__(self, key):
        value = self._data[key]
        try:
            if key == "_meta":
                return Meta(value)
            else:
                return PackageCollection(value)
        except KeyError:
            return value

    def __setitem__(self, key, value):
        if isinstance(value, DataModel):
            self._data[key] = value._data
        else:
            self._data[key] = value

    def dump(self, f, encoding=None):
        encoder = _LockFileEncoder()
        if encoding is None:
            for chunk in encoder.iterencode(self._data):
                f.write(chunk)
        else:
            content = encoder.encode(self._data)
            f.write(content.encode(encoding))

    @property
    def default(self):
        try:
            return self["default"]
        except KeyError:
            raise AttributeError("default") from None

    @default.setter
    def default(self, value):
        self["default"] = value

    @property
    def develop(self):
        try:
            return self["develop"]
        except KeyError:
            raise AttributeError("develop") from None

    @develop.setter
    def develop(self, value):
        self["develop"] = value


def _copy_jsonsafe(value):
    """Deep-copy a value into JSON-safe types."""
    if isinstance(value, (str, numbers.Number)):
        return value
    if isinstance(value, collections_abc.Mapping):
        return {str(k): _copy_jsonsafe(v) for k, v in value.items()}
    if isinstance(value, collections_abc.Iterable):
        return [_copy_jsonsafe(v) for v in value]
    if value is None:  # This doesn't happen often for us.
        return None
    return str(value)


class _LockFileEncoder(json.JSONEncoder):
    """A specialized JSON encoder to convert loaded data into a lock file.

    * The JSON is always prettified with indents and spaces.
    * TOMLKit's container elements are seamlessly encodable.
    * The output is always UTF-8-encoded text, never binary.
    """

    def __init__(self):
        super().__init__(
            indent=4,
            separators=(",", ": "),
            sort_keys=True,
        )

    def encode(self, obj):
        content = super().encode(obj)
        if not isinstance(content, str):
            content = content.decode("utf-8")
        content += "\n"
        return content

    def iterencode(self, obj):
        for chunk in super().iterencode(obj):
            if not isinstance(chunk, str):
                chunk = chunk.decode("utf-8")
            yield chunk
        yield "\n"
