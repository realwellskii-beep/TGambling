"""Размотка сокращалок (bit.ly, clck.ru, lkhq.cc, …) до конечного домена."""

from tgambling.resolve.shortlink import (
    INTERMEDIATE_DOMAINS,
    SHORTENER_DOMAINS,
    ResolveResult,
    resolve_url,
)

__all__ = [
    "INTERMEDIATE_DOMAINS",
    "SHORTENER_DOMAINS",
    "ResolveResult",
    "resolve_url",
]
