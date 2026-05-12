"""Размотка сокращалок (bit.ly, clck.ru, lkhq.cc, …) до конечного домена."""

from tgambling.resolve.shortlink import (
    SHORTENER_DOMAINS,
    ResolveResult,
    resolve_url,
)

__all__ = ["SHORTENER_DOMAINS", "ResolveResult", "resolve_url"]
