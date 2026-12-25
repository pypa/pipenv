"""Distinguish HTTP variant misses from unreadable cache entries."""

from pipenv.patched.pip._vendor.cachecontrol.controller import CacheController
from pipenv.patched.pip._vendor.cachecontrol.serialize import Serializer


class _VariantMiss(Exception):
    """The cached response belongs to a different request variant."""


class _VariantSerializer(Serializer):
    def prepare_response(self, request, cached, body_file=None):
        response = super().prepare_response(request, cached, body_file)
        # CacheControl returns None both for decode failures and for a valid
        # response whose Vary headers don't match. Only the latter reaches
        # this method with decoded headers.
        if response is None and any(
            request.headers.get(header) != value
            for header, value in cached.get("vary", {}).items()
        ):
            if body_file is not None:
                body_file.close()
            raise _VariantMiss
        return response


class VariantCacheController(CacheController):
    def __init__(self, cache):
        super().__init__(cache=cache, serializer=_VariantSerializer())

    def _load_from_cache(self, request):
        # Both cached_request and conditional_headers use this lookup. Never
        # send validators from a different variant when refreshing the page.
        try:
            return super()._load_from_cache(request)
        except _VariantMiss:
            return None
