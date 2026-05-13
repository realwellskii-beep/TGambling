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


def test_export_filtered_csv_full(client: TestClient) -> None:
    r = client.get("/export/domains?fmt=csv&content=full")
    assert r.status_code == 200
    assert "text/csv" in r.headers["content-type"]
    # Полный экспорт включает все колонки.
    assert "rkn_blocked" in r.text
    assert "vavada-mirror.bet" in r.text
    assert "vavada-real.com" in r.text


def test_export_filtered_txt_domains(client: TestClient) -> None:
    r = client.get("/export/domains?fmt=txt&content=domains&rkn=yes")
    assert r.status_code == 200
    assert "text/plain" in r.headers["content-type"]
    # Только домены, по одному на строку. RKN=yes → только vavada-mirror.bet.
    body = r.text.strip()
    assert body == "vavada-mirror.bet"


def test_export_filtered_txt_ips(client: TestClient) -> None:
    r = client.get("/export/domains?fmt=txt&content=ips")
    assert r.status_code == 200
    assert "text/plain" in r.headers["content-type"]
    # Только IP, vavada-mirror.bet → 1.2.3.4.
    assert r.text.strip() == "1.2.3.4"


def test_export_filtered_invalid_format(client: TestClient) -> None:
    r = client.get("/export/domains?fmt=json&content=full")
    assert r.status_code == 422  # FastAPI/pydantic validation


def test_channels_export_csv(client: TestClient) -> None:
    r = client.get("/channels/export?fmt=csv")
    assert r.status_code == 200
    assert "text/csv" in r.headers["content-type"]
    assert "casino_promo" in r.text


def test_channels_export_txt_usernames(client: TestClient) -> None:
    r = client.get("/channels/export?fmt=txt")
    assert r.status_code == 200
    assert "text/plain" in r.headers["content-type"]
    assert r.text.strip() == "@casino_promo"


def test_channels_add_via_post(seeded_db: Path) -> None:
    """POST /channels/add создаёт manual-канал и виден в /channels."""
    from tgambling.web.app import create_app
    app = create_app(db_path=seeded_db)
    c = TestClient(app)

    # JSON-ответ (без accept: text/html).
    r = c.post(
        "/channels/add",
        data={"targets": "@vavada_official, https://t.me/some_promo"},
        headers={"Accept": "application/json"},
    )
    assert r.status_code == 200
    body = r.json()
    assert "vavada_official" in body["added"]
    assert "some_promo" in body["added"]
    assert body["skipped"] == []

    # Канал виден в /channels + помечен manual.
    r = c.get("/channels")
    assert r.status_code == 200
    assert "vavada_official" in r.text
    assert "some_promo" in r.text
    # CSS-классы badge manual должны присутствовать.
    assert "manual" in r.text


def test_channels_add_empty_returns_400(client: TestClient) -> None:
    r = client.post(
        "/channels/add",
        data={"targets": ""},
        headers={"Accept": "application/json"},
    )
    assert r.status_code == 400


def test_manual_channel_appears_in_export_txt(seeded_db: Path) -> None:
    """Добавили manual-канал — он попадает в `manual_only=true` экспорт."""
    from tgambling.web.app import create_app
    app = create_app(db_path=seeded_db)
    c = TestClient(app)

    c.post("/channels/add", data={"targets": "@new_manual_chan"},
           headers={"Accept": "application/json"})
    r = c.get("/channels/export?fmt=txt&manual_only=true")
    assert r.status_code == 200
    assert r.text.strip() == "@new_manual_chan"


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


def test_auth_html_redirects_to_login(
    seeded_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HTML-браузер без cookie → 303 на /login (а не 401)."""
    monkeypatch.setenv("WEB_USER", "admin")
    monkeypatch.setenv("WEB_PASS", "secret")
    from tgambling.web.app import create_app

    app = create_app(db_path=seeded_db)
    c = TestClient(app, follow_redirects=False)
    r = c.get("/domains", headers={"Accept": "text/html"})
    assert r.status_code == 303
    assert r.headers["location"].startswith("/login?next=")


def test_auth_all_protected_routes(
    seeded_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Все API/export-эндпоинты требуют auth (401 без креденшалов)."""
    monkeypatch.setenv("WEB_USER", "admin")
    monkeypatch.setenv("WEB_PASS", "secret")
    from tgambling.web.app import create_app

    app = create_app(db_path=seeded_db)
    c = TestClient(app)
    for path in [
        "/api/stats",
        "/api/domains",
        "/export/domains.csv",
        "/export/domains?fmt=csv&content=full",
        "/channels/export",
    ]:
        r = c.get(path)
        assert r.status_code == 401, f"{path} вернул {r.status_code}"


def test_login_flow_sets_cookie_and_grants_access(
    seeded_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /login → 303 на next + cookie; cookie даёт доступ без basic-auth."""
    monkeypatch.setenv("WEB_USER", "admin")
    monkeypatch.setenv("WEB_PASS", "secret")
    monkeypatch.setenv("WEB_SECRET", "stable-secret-for-tests")
    from tgambling.web.app import create_app

    app = create_app(db_path=seeded_db)
    c = TestClient(app, follow_redirects=False)

    # Неверный пароль — 401 + форма.
    r = c.post("/login", data={"user": "admin", "password": "WRONG", "next": "/"})
    assert r.status_code == 401
    assert "неверный" in r.text.lower() or "wrong" in r.text.lower() or "errr" in r.text.lower() or "error" in r.text.lower()

    # Верный пароль — 303 на /, есть Set-Cookie.
    r = c.post("/login", data={"user": "admin", "password": "secret", "next": "/domains"})
    assert r.status_code == 303
    assert r.headers["location"] == "/domains"
    assert "tg_auth=" in r.headers.get("set-cookie", "")

    # Cookie остаётся в клиенте — следующий запрос /domains проходит без basic-auth.
    r = c.get("/domains")
    assert r.status_code == 200, r.text

    # Logout очищает cookie.
    r = c.post("/logout")
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_domains_filter_primary_source(client: TestClient) -> None:
    """source=tg включает только домены, видимые из TG (в т.ч. tg+ct).
    source=ct — только чисто CT. Приоритет TG > CT."""
    # vavada-mirror.bet — только TG.
    # vavada-real.com — только CT.
    r = c_tg = client.get("/domains?source=tg")
    assert r.status_code == 200
    assert "vavada-mirror.bet" in c_tg.text
    assert "vavada-real.com" not in c_tg.text

    c_ct = client.get("/domains?source=ct")
    assert c_ct.status_code == 200
    assert "vavada-real.com" in c_ct.text
    assert "vavada-mirror.bet" not in c_ct.text


def test_api_domains_filter_date_range(client: TestClient) -> None:
    """from/to фильтруют по first_seen_at."""
    # Все first_seen_at стоят на now() при record_domain_seen → берём всегда.
    r = client.get("/api/domains?preset=7d")
    assert r.status_code == 200
    assert r.json()["total"] == 2

    # to=далекое прошлое — пусто.
    r = client.get("/api/domains?to=2000-01-01")
    assert r.status_code == 200
    assert r.json()["total"] == 0

    # from=далёкое будущее — пусто.
    r = client.get("/api/domains?from=2099-01-01")
    assert r.status_code == 200
    assert r.json()["total"] == 0


def test_dashboard_new_window_counters(client: TestClient) -> None:
    """Дашборд считает new_24h / new_7d / new_30d."""
    r = client.get("/api/stats")
    assert r.status_code == 200
    body = r.json()
    # Свежезаписанные домены попадают во все три окна.
    assert body["new_24h"] == 2
    assert body["new_7d"] == 2
    assert body["new_30d"] == 2
    # rkn_blocked=1 → один из них в РКН.
    assert body["new_7d_blocked"] == 1


def test_domains_response_has_primary_source(client: TestClient) -> None:
    r = client.get("/api/domains?source=tg")
    assert r.status_code == 200
    rows = r.json()["rows"]
    assert all(row["primary_source"] == "tg" for row in rows), rows
