"""Тесты RKN-чекера: индекс exact/wildcard + parent-matching."""

from __future__ import annotations

from tgambling.discovery.rkn import RknIndex


def test_exact_match() -> None:
    idx = RknIndex(exact=frozenset({"casino.example"}), wildcard=frozenset())
    blocked, reason = idx.is_blocked("casino.example")
    assert blocked
    assert reason == "exact"


def test_wildcard_match_self() -> None:
    # Сам домен в реестре как *.example.com → wildcard-self.
    idx = RknIndex(exact=frozenset(), wildcard=frozenset({"casino.example"}))
    blocked, reason = idx.is_blocked("casino.example")
    assert blocked
    assert reason == "wildcard-self"


def test_wildcard_match_subdomain() -> None:
    # В реестре *.example.com → блокирует sub.example.com.
    idx = RknIndex(exact=frozenset(), wildcard=frozenset({"example.com"}))
    blocked, reason = idx.is_blocked("sub.example.com")
    assert blocked
    assert reason == "wildcard:*.example.com"


def test_parent_exact_match() -> None:
    # exact-запись родительского домена — тоже считаем заблокированным.
    idx = RknIndex(exact=frozenset({"example.com"}), wildcard=frozenset())
    blocked, reason = idx.is_blocked("sub.example.com")
    assert blocked
    assert reason == "parent:example.com"


def test_no_match() -> None:
    idx = RknIndex(exact=frozenset({"other.com"}), wildcard=frozenset({"another.com"}))
    blocked, reason = idx.is_blocked("legit.example.org")
    assert not blocked
    assert reason == ""


def test_check_domains_batch() -> None:
    from tgambling.discovery.rkn import check_domains_batch

    idx = RknIndex(exact=frozenset({"a.com"}), wildcard=frozenset({"b.org"}))
    rows = check_domains_batch(["a.com", "b.org", "c.com", "sub.b.org"], idx)
    assert rows == [
        {"domain": "a.com", "rkn_blocked": "yes", "rkn_reason": "exact"},
        {"domain": "b.org", "rkn_blocked": "yes", "rkn_reason": "wildcard-self"},
        {"domain": "c.com", "rkn_blocked": "no", "rkn_reason": ""},
        {"domain": "sub.b.org", "rkn_blocked": "yes", "rkn_reason": "wildcard:*.b.org"},
    ]
