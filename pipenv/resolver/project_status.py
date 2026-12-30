"""PEP 792 status belongs to a project page, even one with no files."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProjectStatus:
    status: str
    reason: str | None = None

    @classmethod
    def parse(cls, value: object) -> ProjectStatus | None:
        if not isinstance(value, dict):
            return None
        # PyPI and the PEP's example use "status", the prose uses "state".
        status = value.get("status", value.get("state"))
        if status not in ("active", "archived", "deprecated", "quarantined"):
            return None
        reason = value.get("reason")
        if not isinstance(reason, str):
            return cls(status)
        # Index text is untrusted. Drop URL userinfo and query strings before
        # truncating so a cut through the authority cannot expose a password.
        words = []
        for word in reason.split():
            if "://" in word or word.startswith("//"):
                word = word.partition("?")[0].partition("#")[0]
                if "@" in word:
                    word = "[redacted]"
            words.append(word)
        text = " ".join(words)
        return cls(status, "".join(c for c in text if c.isprintable())[:300] or None)
