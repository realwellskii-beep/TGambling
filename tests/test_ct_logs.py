"""Тесты CT-logs discovery (crt.sh)."""

from __future__ import annotations

import json
from pathlib import Path

import aiohttp
import pytest
from aioresponses import aioresponses

from tgambling.discovery.ct_logs import (
    CertRecord,
    expand_domains,
    fetch_crtsh,
)
from tgambling.discovery.ct_runner import run_ct_poll
from tgambling.storage import connect

_SAMPLE_CRTSH = [
    {
        "issuer_ca_id": 295813,
        "issuer_name": "C=US, O=Let's Encrypt, CN=E7",
        "common_name": "1xbet--apk.com",
        "name_value": "*.1xbet--apk.com\n1xbet--apk.com",
        "id": 25804211082,
        "entry_timestamp": "2026-04-24T13:52:20.601",
        "not_before": "2026-04-24T13:42:19",
        "not_after": "2026-07-23T13:50:57",
    },
    {
        "issuer_ca_id": 295813,
        "issuer_name": "C=US, O=Let's Encrypt, CN=E7",
        "common_name": "1xbet--game.com",
        "name_value": "*.1xbet--game.com\n1xbet--game.com",
        "id": 25577860752,
        "entry_timestamp": "2026-04-17T12:39:03.151",
        "not_before": "2026-04-17T11:40:32",
        "not_after": "2026-07-16T11:40:31",
    },
    {
        "issuer_ca_id": 999,
        "issuer_name": "C=US, O=Let's Encrypt, CN=E7",
        # Этот сертификат НЕ содержит keyword в registrable domain — фильтр
        # expand_domains должен его отбросить.
        "common_name": "unrelated-site.org",
        "name_value": "unrelated-site.org",
        "id": 99999999,
        "entry_timestamp": "2026-04-01T00:00:00",
        "not_before": "2026-04-01T00:00:00",
        "not_after": "2026-07-01T00:00:00",
    },
]


def test_expand_domains_strips_wildcard_and_dedupes() -> None:
    cert = CertRecord(
        crt_sh_id=1,
        common_name="1xbet--apk.com",
        name_value="*.1xbet--apk.com\n1xbet--apk.com\nadmin.1xbet--apk.com",
        issuer_name=None,
        not_before=None,
        not_after=None,
    )
    domains = expand_domains(cert)
    assert domains == {"1xbet--apk.com"}


def test_expand_domains_filters_by_keyword() -> None:
    cert = CertRecord(
        crt_sh_id=1,
        common_name="1xbet--apk.com",
        # В таком же сертификате — keyword-cousin домен:
        name_value="1xbet--apk.com\nsomething-else.com",
        issuer_name=None,
        not_before=None,
        not_after=None,
    )
    # Без keyword'а — оба пройдут.
    assert expand_domains(cert) == {"1xbet--apk.com", "something-else.com"}
    # С keyword'ом 1xbet — только один.
    assert expand_domains(cert, keyword="1xbet") == {"1xbet--apk.com"}


def test_expand_domains_skips_invalid() -> None:
    cert = CertRecord(
        crt_sh_id=1,
        common_name="admin@example.com",  # email
        name_value="just-words-no-dot\n*.foo\n*.1xbet.com",
        issuer_name=None,
        not_before=None,
        not_after=None,
    )
    # Email в CN отбросится; "just-words-no-dot" без TLD — отбросится;
    # "*.foo" без registrable TLD — отбросится; "*.1xbet.com" → "1xbet.com".
    assert expand_domains(cert) == {"1xbet.com"}


@pytest.mark.asyncio
async def test_fetch_crtsh_parses_response() -> None:
    with aioresponses() as m:
        m.get(
            "https://crt.sh/?q=%251xbet%25&output=json",
            status=200,
            body=json.dumps(_SAMPLE_CRTSH),
        )
        async with aiohttp.ClientSession() as s:
            certs = await fetch_crtsh("1xbet", session=s)
    assert len(certs) == 3
    assert certs[0].crt_sh_id == 25804211082
    assert certs[0].common_name == "1xbet--apk.com"


@pytest.mark.asyncio
async def test_fetch_crtsh_returns_empty_on_error() -> None:
    with aioresponses() as m:
        m.get(
            "https://crt.sh/?q=%25unknown%25&output=json",
            status=500,
            body="Internal Server Error",
        )
        async with aiohttp.ClientSession() as s:
            certs = await fetch_crtsh("unknown", session=s)
    assert certs == []


@pytest.mark.asyncio
async def test_run_ct_poll_persists_and_dedupes(tmp_path: Path) -> None:
    db = tmp_path / "ct.db"

    with aioresponses() as m:
        m.get(
            "https://crt.sh/?q=%251xbet%25&output=json",
            status=200,
            body=json.dumps(_SAMPLE_CRTSH),
        )
        stats = await run_ct_poll(
            db_path=db, keywords=["1xbet"], delay_between_sec=0
        )

    # 3 сертификата прислано, но третий (unrelated-site.org) НЕ должен
    # породить домен — он не содержит "1xbet".
    assert stats.certs_total == 3
    assert stats.certs_new == 3
    assert stats.new_domains == {"1xbet--apk.com", "1xbet--game.com"}

    # Повторный запуск — те же crt_sh_id, не должны дублироваться.
    with aioresponses() as m:
        m.get(
            "https://crt.sh/?q=%251xbet%25&output=json",
            status=200,
            body=json.dumps(_SAMPLE_CRTSH),
        )
        stats2 = await run_ct_poll(
            db_path=db, keywords=["1xbet"], delay_between_sec=0
        )
    assert stats2.certs_new == 0
    assert stats2.domains_new == 0

    with connect(db) as conn:
        n_certs = conn.execute("SELECT COUNT(*) FROM ct_certificates").fetchone()[0]
        n_doms = conn.execute("SELECT COUNT(*) FROM ct_domains").fetchone()[0]
        assert n_certs == 3
        # ct_domains: 2 уникальных domain × 1 cert = 2 строки (3-й cert
        # не дал домена из-за keyword-фильтра).
        assert n_doms == 2

        # И они должны фигурировать в общем `domains`-репо тоже.
        rows = conn.execute(
            "SELECT domain, mention_count FROM domains WHERE domain LIKE '1xbet%'"
        ).fetchall()
        names = {r["domain"] for r in rows}
        assert names == {"1xbet--apk.com", "1xbet--game.com"}
