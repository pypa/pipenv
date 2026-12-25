from __future__ import annotations

import codecs
from typing import Any

from .core import (
    IDNABidiError,
    IDNAError,
    _bidi_ulabel,
    _is_rtl_label,
    _max_domain_length,
    _unicode_dots_re,
    alabel,
    check_bidi,
    decode,
    encode,
    ulabel,
)


def _bidi_ready(ulabels: list[str], bidi: bool, final: bool) -> tuple[int, bool]:
    """Return how many of ``ulabels`` may be emitted, and whether the domain
    is now known to be a Bidi domain name (:rfc:`5893` §2).

    In a Bidi domain name every label must satisfy the Bidi Rule. Until an
    RTL label is seen, a label that fails the rule is held back, along with
    everything after it, in case an RTL label follows.
    """
    if bidi or any(map(_is_rtl_label, ulabels)):
        for label in ulabels:
            check_bidi(label, check_ltr=True)
        return len(ulabels), True
    if not final:
        return next((i for i, label in enumerate(ulabels) if not _passes_bidi(label)), len(ulabels)), False
    return len(ulabels), False


def _passes_bidi(label: str) -> bool:
    try:
        return check_bidi(label, check_ltr=True)
    except IDNABidiError:
        return False


class Codec(codecs.Codec):
    """Stateless IDNA 2008 codec.

    Implements the :class:`codecs.Codec` protocol so that the whole-domain
    encoder (:func:`idna.encode`) and decoder (:func:`idna.decode`) are
    accessible through the standard codec machinery as ``"idna2008"``.

    Only the ``"strict"`` error handler is supported; any other handler
    raises :exc:`~idna.IDNAError`.
    """

    def encode(self, data: str, errors: str = "strict") -> tuple[bytes, int]:  # ty: ignore[invalid-method-override]
        if errors != "strict":
            raise IDNAError(f'Unsupported error handling "{errors}"', code="unsupported_errors")

        if not data:
            return b"", 0

        return encode(data), len(data)

    def decode(self, data: bytes, errors: str = "strict") -> tuple[str, int]:  # ty: ignore[invalid-method-override]
        if errors != "strict":
            raise IDNAError(f'Unsupported error handling "{errors}"', code="unsupported_errors")

        if not data:
            return "", 0

        return decode(data), len(data)


class IncrementalEncoder(codecs.BufferedIncrementalEncoder):
    """Incremental IDNA 2008 encoder.

    Buffers a partial trailing label across calls until either the next
    label separator is seen or ``final=True``, so that streamed input is
    encoded one whole label at a time. Any of the four Unicode label
    separators (``U+002E``, ``U+3002``, ``U+FF0E``, ``U+FF61``) ends a
    label; the result always uses ``U+002E`` as the separator.

    The 253-octet domain length limit (254 with a trailing dot) that
    :func:`idna.encode` enforces is applied to the accumulated output, so
    that streaming a name and encoding it in one shot either both succeed
    with the same result or both raise :exc:`~idna.IDNAError`. The Bidi
    Rule is applied across labels in the same way, so a label that would
    break it is not returned until it is known no right-to-left label
    follows.

    Only the ``"strict"`` error handler is supported.
    """

    def __init__(self, errors: str = "strict") -> None:
        super().__init__(errors)
        self._emitted = 0  # octets returned so far
        self._trailing_dot = False  # whether the output so far ends with "."
        self._bidi = False  # whether a right-to-left label has been returned

    def reset(self) -> None:
        super().reset()
        self._emitted = 0
        self._trailing_dot = False
        self._bidi = False

    def getstate(self) -> Any:
        if not self.buffer and not self._emitted:
            return 0
        return (self.buffer, self._emitted, self._trailing_dot, self._bidi)

    def setstate(self, state: Any) -> None:
        if state:
            self.buffer, self._emitted, self._trailing_dot, self._bidi = state
        else:
            self.reset()

    def _buffer_encode(self, data: str, errors: str, final: bool) -> tuple[bytes, int]:  # ty: ignore[invalid-method-override]
        if errors != "strict":
            raise IDNAError(f'Unsupported error handling "{errors}"', code="unsupported_errors")

        # Encoding never shrinks input, so reject overlong input up front.
        if self._emitted + len(data) > _max_domain_length + 1:
            raise IDNAError("Domain too long", code="domain_too_long")

        result_bytes = b""
        size = 0
        bidi = self._bidi
        if data:
            labels = _unicode_dots_re.split(data)
            trailing_dot = b""
            if labels:
                if not labels[-1]:
                    trailing_dot = b"."
                    del labels[-1]
                elif not final:
                    # Keep potentially unfinished label until the next call
                    del labels[-1]
                    if labels:
                        trailing_dot = b"."

            result = [alabel(label) for label in labels]
            count, bidi = _bidi_ready([_bidi_ulabel(label) for label in labels], self._bidi, final)
            if count < len(labels):
                del labels[count:], result[count:]
                trailing_dot = b"." if labels else b""
            for label in labels:
                if size:
                    size += 1
                size += len(label)

            result_bytes = b".".join(result) + trailing_dot
            size += len(trailing_dot)

        # Mirror encode(): the whole name may not exceed 253 octets, or 254
        # when it ends with a dot. Until the input is final a trailing dot
        # may still arrive, so only the 254-octet ceiling applies before then.
        # Update state only after the check passes, so a failure leaves it intact.
        next_emitted = self._emitted + len(result_bytes)
        next_trailing_dot = result_bytes.endswith(b".") if result_bytes else self._trailing_dot
        may_end_with_dot = next_trailing_dot or not final
        if next_emitted > _max_domain_length + may_end_with_dot:
            raise IDNAError("Domain too long", code="domain_too_long")
        self._emitted = next_emitted
        self._trailing_dot = next_trailing_dot
        self._bidi = bidi
        return result_bytes, size


class IncrementalDecoder(codecs.BufferedIncrementalDecoder):
    """Incremental IDNA 2008 decoder.

    Buffers a partial trailing label across calls until either the next
    label separator is seen or ``final=True``, so that streamed input is
    decoded one whole label at a time.

    The 254-octet input length limit that :func:`idna.decode` enforces is
    applied to the accumulated input, so that streaming a name and decoding
    it in one shot either both succeed with the same result or both raise
    :exc:`~idna.IDNAError`. The Bidi Rule is applied across labels as in
    :class:`IncrementalEncoder`.

    Only the ``"strict"`` error handler is supported.
    """

    def __init__(self, errors: str = "strict") -> None:
        super().__init__(errors)
        self._consumed = 0  # input octets consumed so far
        self._bidi = False  # whether a right-to-left label has been returned

    def reset(self) -> None:
        super().reset()
        self._consumed = 0
        self._bidi = False

    def getstate(self) -> tuple[bytes, int]:
        # The codecs protocol wants an int, so pack the Bidi flag into bit 0.
        return (self.buffer, self._consumed << 1 | self._bidi)

    def setstate(self, state: tuple[bytes, int]) -> None:
        self.buffer, packed = state
        self._consumed, self._bidi = packed >> 1, bool(packed & 1)

    def _buffer_decode(self, data: Any, errors: str, final: bool) -> tuple[str, int]:  # ty: ignore[invalid-method-override]
        if errors != "strict":
            raise IDNAError(f'Unsupported error handling "{errors}"', code="unsupported_errors")

        if not data:
            return ("", 0)

        if not isinstance(data, str):
            try:
                data = str(data, "ascii")
            except UnicodeDecodeError as err:
                raise IDNAError("Invalid ASCII in A-label", code="invalid_ascii") from err

        # Mirror decode(), which rejects input longer than 254 characters
        # (253 plus a possible trailing dot) before looking at any label.
        # ``data`` is the unconsumed buffer plus the new input, so this is
        # the total seen so far.
        if self._consumed + len(data) > _max_domain_length + 1:
            raise IDNAError("Domain too long", code="domain_too_long")

        labels = _unicode_dots_re.split(data)
        trailing_dot = ""
        if labels:
            if not labels[-1]:
                trailing_dot = "."
                del labels[-1]
            elif not final:
                # Keep potentially unfinished label until the next call
                del labels[-1]
                if labels:
                    trailing_dot = "."

        result = [ulabel(label) for label in labels]
        count, self._bidi = _bidi_ready(result, self._bidi, final)
        if count < len(labels):
            del labels[count:], result[count:]
            trailing_dot = "." if labels else ""
        size = 0
        for label in labels:
            if size:
                size += 1
            size += len(label)

        result_str = ".".join(result) + trailing_dot
        size += len(trailing_dot)
        self._consumed += size
        return (result_str, size)


class StreamWriter(Codec, codecs.StreamWriter):
    pass


class StreamReader(Codec, codecs.StreamReader):
    pass


def search_function(name: str) -> codecs.CodecInfo | None:
    """Codec search function registered with :mod:`codecs`.

    Returns a :class:`codecs.CodecInfo` for the ``"idna2008"`` codec name
    so that ``str.encode("idna2008")`` and ``bytes.decode("idna2008")``
    invoke the IDNA 2008 codec defined in this module.

    :param name: The codec name being looked up.
    :returns: A :class:`codecs.CodecInfo` instance if ``name`` is
        ``"idna2008"``, otherwise ``None``.
    """
    if name != "idna2008":
        return None
    return codecs.CodecInfo(
        name=name,
        encode=Codec().encode,
        decode=Codec().decode,  # type: ignore
        incrementalencoder=IncrementalEncoder,
        incrementaldecoder=IncrementalDecoder,
        streamwriter=StreamWriter,
        streamreader=StreamReader,
    )


codecs.register(search_function)
