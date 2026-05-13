"""Тесты web-UI: смоук на основные роуты + проверка фильтров."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tgambling.storage import (
    connect,
    init_db,
    insert_ct_domain,
    record_domain_seen,
    upsert_ct_certificate,
)


@pytest.fixture
def seeded_db(tmp_path: Path) -> Path:
    db = tmp_path / "test.db"
    init_db(db)
    with connect(db) as conn:
        # Один TG-канал с одним сообщением и URL.
        conn.execute(
            "INSERT INTO channels (tg_id, username, title, first_seen_at) "
            "VALUES (1, 'casino_promo', 'Casino Promo', '2026-01-01')"
        )
        conn.execute(
            "INSERT INTO messages (channel_id, tg_msg_id, posted_at, text) "
            "VALUES (1, 1, '2026-01-01', 'http://vavada-mirror.bet')"
        )
        conn.execute(
            "INSERT INTO extracted_urls (message_id, url, domain, host) "
            "VALUES (1, 'http://vavada-mirror.bet', 'vavada-mirror.bet', 'vavada-mirror.bet')"
        )
        record_domain_seen(conn, domain="vavada-mirror.bet", increment=3)
        # CT-домен.
        cid = upsert_ct_certificate(
            conn,
            crt_sh_id=999,
            keyword="vavada",
            common_name="vavada-real.com",
            name_value="vavada-real.com",
            issuer_name="LetsEncrypt",
            not_before="2026-01-01",
            not_after="2026-04-01",
        )
        assert cid is not None
        insert_ct_domain(conn, domain="vavada-real.com", cert_id=cid)
        record_domain_seen(conn, domain="vavada-real.com", increment=2)
        # Простановка RKN/DNS для проверки фильтров.
        conn.execute(
            "UPDATE domains SET rkn_blocked = 'yes', rkn_reason = 'exact', "
            "dns_status = 'alive', dns_ips = '1.2.3.4' WHERE domain = 'vavada-mirror.bet'"
        )
        conn.execute(
            "UPDATE domains SET rkn_blocked = 'no', dns_status = 'nxdomain' "
            "WHERE domain = 'vavada-real.com'"
        )
    return db


@pytest.fixture
def client(seeded_db: Path):
    from tgambling.web.app import create_app

    app = create_app(db_path=seeded_db)
    return TestClient(app)


def test_healthz(client: TestClient) -> None:
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_dashboard_renders(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200, r.text
    assert "Dashboard" in r.text
    assert "vavada" in r.text.lower()


def test_domains_list(client: TestClient) -> None:
    r = client.get("/domains")
    assert r.status_code == 200, r.text
    assert "vavada-mirror.bet" in r.text
    assert "vavada-real.com" in r.text


def test_domains_filter_rkn(client: TestClient) -> None:
    r = client.get("/domains?rkn=yes")
    assert r.status_code == 200
    assert "vavada-mirror.bet" in r.text
    # vavada-real.com — rkn=no, не должно быть.
    assert "vavada-real.com" not in r.text


def test_domains_filter_dns(client: TestClient) -> None:
    r = client.get("/domains?dns=alive")
    assert r.status_code == 200
    assert "vavada-mirror.bet" in r.text
    assert "vavada-real.com" not in r.text


def test_domain_card(client: TestClient) -> None:
    r = client.get("/domains/vavada-mirror.bet")
    assert r.status_code == 200, r.text
    assert "vavada-mirror.bet" in r.text
    assert "casino_promo" in r.text  # имя канала


def test_domain_card_404(client: TestClient) -> None:
    r = client.get("/domains/nonexistent-asdf.com")
    assert r.status_code == 404


def test_channels(client: TestClient) -> None:
    r = client.get("/channels")
    assert r.status_code == 200
    assert "casino_promo" in r.text


def test_jobs(client: TestClient) -> None:
    r = client.get("/jobs")
    assert r.status_code == 200
    assert "Jobs" in r.text


def test_api_stats(client: TestClient) -> None:
    r = client.get("/api/stats")
    assert r.status_code == 200
    body = r.json()
    assert body["total_domains"] == 2
    assert body["rkn_blocked"] == 1
    assert body["dns_alive"] == 1


def test_api_domains(client: TestClient) -> None:
    r = client.get("/api/domains")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    domains = [row["domain"] for row in body["rows"]]
    assert "vavada-mirror.bet" in domains
    assert "vavada-real.com" in domains


def test_export_csv(client: TestClient) -> None:
    r = client.get("/export/domains.csv")
    assert r.status_code == 200
    assert "text/csv" in r.headers["content-type"]
    assert "vavada-mirror.bet" in r.text


def test_auth_when_env_set(seeded_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEB_USER", "admin")
    monkeypatch.setenv("WEB_PASS", "secret")
    from tgambling.web.app import create_app

    app = create_app(db_path=seeded_db)
    c = TestClient(app)

    # Без auth — 401.
    r = c.get("/")
    assert r.status_code == 401

    # Со wrong auth — 401.
    r = c.get("/", auth=("admin", "wrong"))
    assert r.status_code == 401

    # С верным auth — 200.
    r = c.get("/", auth=("admin", "secret"))
    assert r.status_code == 200

    # /healthz без auth должен быть открыт.
    r = c.get("/healthz")
    assert r.status_code == 200
