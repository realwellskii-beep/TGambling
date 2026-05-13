"""FastAPI-app для web-UI TGambling.

Маршруты:

  GET  /                  — дашборд
  GET  /domains           — таблица доменов (фильтры, сортировка)
  GET  /domains/{domain}  — карточка одного домена
  GET  /channels          — таблица TG-каналов
  GET  /jobs              — таблица фоновых задач + кнопки запуска
  POST /jobs/{name}/run   — запустить crawl/resolve/ct-poll/rkn-check/dns-check

Аутентификация: HTTP Basic. Включается, если задан `WEB_USER` + `WEB_PASS` в env.
Если не задано — UI открыт (полезно для localhost-разработки), но в prod-deploy
скрипт обязательно установит эти переменные.

Шаблоны: Jinja2 + HTMX (зависимостей фронта нет, всё server-rendered).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import time as _time
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Cookie, Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from tgambling.config import Config
from tgambling.storage import connect, init_db
from tgambling.web import jobs as jobs_mod
from tgambling.web import queries

log = logging.getLogger(__name__)

_TEMPLATES_DIR = Path(__file__).parent / "templates"
_STATIC_DIR = Path(__file__).parent / "static"


def _setup_templates() -> Jinja2Templates:
    templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))
    templates.env.globals.update({
        "app_name": "TGambling",
    })
    return templates


# Куки-сессия выдаётся на 7 дней. Подпись — HMAC-SHA256 по секрету.
_COOKIE_NAME = "tg_auth"
_COOKIE_TTL_SEC = 7 * 24 * 3600


def _session_secret() -> bytes:
    """Секрет для подписи cookie. Берётся из ENV `WEB_SECRET`,
    иначе деривируется из WEB_PASS (чтобы рестарт не ломал сессии).
    """
    raw = os.environ.get("WEB_SECRET") or os.environ.get("WEB_PASS") or "insecure-dev-fallback"
    return hashlib.sha256(raw.encode("utf-8")).digest()


def _make_session_cookie(username: str) -> str:
    """Подписать триплет (user, expire_ts) HMAC'ом, вернуть cookie-валю."""
    exp = int(_time.time()) + _COOKIE_TTL_SEC
    payload = f"{username}|{exp}"
    sig = hmac.new(_session_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}|{sig}"


def _verify_session_cookie(value: str) -> str | None:
    """Вернуть username из cookie или None если подпись/срок битые."""
    parts = value.split("|")
    if len(parts) != 3:
        return None
    user, exp_str, sig = parts
    try:
        exp = int(exp_str)
    except ValueError:
        return None
    if exp < int(_time.time()):
        return None
    expected = hmac.new(
        _session_secret(), f"{user}|{exp}".encode(), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return None
    return user


def _make_auth_dependency():
    user = os.environ.get("WEB_USER")
    password = os.environ.get("WEB_PASS")
    if not user or not password:
        log.warning(
            "WEB_USER/WEB_PASS not set — auth DISABLED. "
            "Do NOT expose this to public internet."
        )

        async def _no_auth() -> str:
            return "anonymous"

        return _no_auth

    security = HTTPBasic(auto_error=False)

    def _check(
        request: Request,
        creds: HTTPBasicCredentials | None = Depends(security),
        tg_auth: str | None = Cookie(default=None, alias=_COOKIE_NAME),
    ) -> str:
        # 1. Куки-сессия — для браузерных посещений.
        if tg_auth:
            cookie_user = _verify_session_cookie(tg_auth)
            if cookie_user and secrets.compare_digest(cookie_user, user):
                return cookie_user
        # 2. Basic-auth — для curl/CI/скриптов.
        if creds is not None:
            ok_u = secrets.compare_digest(creds.username, user)
            ok_p = secrets.compare_digest(creds.password, password)
            if ok_u and ok_p:
                return creds.username
        # 3. HTML-запрос — редирект на /login. Бинарные/API запросы — 401.
        accept = request.headers.get("accept", "")
        if "text/html" in accept and request.method == "GET":
            next_url = request.url.path
            if request.url.query:
                next_url += "?" + request.url.query
            from urllib.parse import quote
            raise HTTPException(
                status_code=status.HTTP_303_SEE_OTHER,
                headers={"Location": f"/login?next={quote(next_url)}"},
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )

    return _check


def _get_db_path() -> Path:
    return Config.load().db_path


def create_app(*, db_path: Path | None = None) -> FastAPI:
    """Собрать FastAPI-приложение."""

    templates = _setup_templates()
    auth = _make_auth_dependency()
    db_p = db_path or _get_db_path()
    init_db(db_p)
    runner = jobs_mod.init_runner(db_p.parent / "jobs.json")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> Any:
        log.info("Starting TGambling web on db=%s", db_p)
        yield
        log.info("Stopping TGambling web")

    app = FastAPI(title="TGambling", version="0.3.0", lifespan=lifespan)
    if _STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    # ---- helpers ----
    def _conn() -> Iterator:
        with connect(db_p) as conn:
            yield conn

    # ---- routes ----
    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/login", response_class=HTMLResponse)
    async def login_get(request: Request, next: str = "/") -> Any:
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"next": next, "error": None},
        )

    @app.post("/login")
    async def login_post(request: Request) -> Any:
        form = await request.form()
        user_env = os.environ.get("WEB_USER")
        pass_env = os.environ.get("WEB_PASS")
        next_url = str(form.get("next") or "/")
        # Если auth выключен — просто редиректим без cookie.
        if not user_env or not pass_env:
            return RedirectResponse(url=next_url, status_code=303)
        u_in = str(form.get("user") or "")
        p_in = str(form.get("password") or "")
        ok_u = secrets.compare_digest(u_in, user_env)
        ok_p = secrets.compare_digest(p_in, pass_env)
        if not (ok_u and ok_p):
            return templates.TemplateResponse(
                request=request,
                name="login.html",
                context={"next": next_url, "error": "неверный логин или пароль"},
                status_code=401,
            )
        cookie = _make_session_cookie(u_in)
        resp = RedirectResponse(url=next_url, status_code=303)
        resp.set_cookie(
            _COOKIE_NAME,
            cookie,
            max_age=_COOKIE_TTL_SEC,
            httponly=True,
            samesite="lax",
            secure=False,  # за nginx-proxy с HTTPS: nginx уже секурит соединение.
        )
        return resp

    @app.post("/logout")
    async def logout_post() -> Any:
        resp = RedirectResponse(url="/login", status_code=303)
        resp.delete_cookie(_COOKIE_NAME)
        return resp

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request, _: str = Depends(auth)) -> Any:
        with connect(db_p) as conn:
            stats = queries.dashboard_stats(conn)
            brands = queries.brand_breakdown(conn)
            top_threats = queries.list_domains(
                conn, rkn="no", dns="alive", limit=20
            )[0] + queries.list_domains(
                conn, rkn="unknown", dns="alive", limit=20
            )[0]
            # Простой order: первые те, у кого больше mention_count.
            top_threats.sort(key=lambda r: -int(r["mention_count"]))
            top_threats = top_threats[:10]
        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context={
                "stats": stats,
                "brands": brands,
                "top_threats": top_threats,
            },
        )

    @app.get("/domains", response_class=HTMLResponse)
    async def domains_list(
        request: Request,
        search: str | None = Query(None),
        source: str | None = Query(None),
        rkn: str | None = Query(None),
        dns: str | None = Query(None),
        brand: str | None = Query(None),
        from_date: str | None = Query(None, alias="from"),
        to_date: str | None = Query(None, alias="to"),
        preset: str | None = Query(None),
        sort: str = Query("mention_count_desc"),
        page: int = Query(1, ge=1),
        per_page: int = Query(50, ge=10, le=500),
        _: str = Depends(auth),
    ) -> Any:
        # Quick-preset «24h/7d/30d/all» перебивает from_date/to_date.
        from_date_eff, to_date_eff = _resolve_preset(preset, from_date, to_date)
        offset = (page - 1) * per_page
        with connect(db_p) as conn:
            rows, total = queries.list_domains(
                conn,
                search=search or None,
                source=source or None,
                rkn=rkn or None,
                dns=dns or None,
                brand=brand or None,
                from_date=from_date_eff,
                to_date=to_date_eff,
                sort=sort,
                limit=per_page,
                offset=offset,
            )
            brands = queries.brand_breakdown(conn)
        return templates.TemplateResponse(
            request=request,
            name="domains.html",
            context={
                "rows": rows,
                "total": total,
                "filters": {
                    "search": search or "",
                    "source": source or "",
                    "rkn": rkn or "",
                    "dns": dns or "",
                    "brand": brand or "",
                    "from": from_date or "",
                    "to": to_date or "",
                    "preset": preset or "",
                    "sort": sort,
                },
                "page": page,
                "per_page": per_page,
                "pages": (total + per_page - 1) // per_page if total else 1,
                "brands": brands,
            },
        )

    @app.get("/domains/{domain}", response_class=HTMLResponse)
    async def domain_card(
        request: Request, domain: str, _: str = Depends(auth)
    ) -> Any:
        with connect(db_p) as conn:
            data = queries.domain_detail(conn, domain)
        if not data:
            return HTMLResponse(
                f"<p>Domain {domain!r} not found.</p>",
                status_code=404,
            )
        return templates.TemplateResponse(
            request=request,
            name="domain.html",
            context={"domain": domain, **data},
        )

    @app.get("/channels", response_class=HTMLResponse)
    async def channels_list(
        request: Request,
        page: int = Query(1, ge=1),
        per_page: int = Query(50, ge=10, le=500),
        _: str = Depends(auth),
    ) -> Any:
        offset = (page - 1) * per_page
        with connect(db_p) as conn:
            rows = queries.list_channels(conn, limit=per_page, offset=offset)
            total = conn.execute("SELECT COUNT(*) FROM channels").fetchone()[0]
        return templates.TemplateResponse(
            request=request,
            name="channels.html",
            context={
                "rows": rows,
                "total": total,
                "page": page,
                "per_page": per_page,
                "pages": (total + per_page - 1) // per_page if total else 1,
            },
        )

    @app.get("/jobs", response_class=HTMLResponse)
    async def jobs_list(request: Request, _: str = Depends(auth)) -> Any:
        return templates.TemplateResponse(
            request=request,
            name="jobs.html",
            context={"jobs": runner.list()},
        )

    @app.get("/jobs/_fragment", response_class=HTMLResponse)
    async def jobs_fragment(request: Request, _: str = Depends(auth)) -> Any:
        """HTMX-фрагмент для авто-обновления таблицы джоб."""
        return templates.TemplateResponse(
            request=request,
            name="_jobs_table.html",
            context={"jobs": runner.list()},
        )

    @app.post("/jobs/{name}/run")
    async def jobs_run(name: str, _: str = Depends(auth)) -> Any:
        from tgambling.web.job_funcs import build_job

        try:
            func = build_job(name, db_p)
        except KeyError:
            raise HTTPException(404, f"Unknown job: {name}") from None
        rec = await runner.run(name, func)
        return JSONResponse({"id": rec.id, "name": rec.name})

    @app.get("/api/domains")
    async def api_domains(
        search: str | None = Query(None),
        source: str | None = Query(None),
        rkn: str | None = Query(None),
        dns: str | None = Query(None),
        brand: str | None = Query(None),
        from_date: str | None = Query(None, alias="from"),
        to_date: str | None = Query(None, alias="to"),
        preset: str | None = Query(None),
        limit: int = Query(100, ge=1, le=2000),
        offset: int = Query(0, ge=0),
        _: str = Depends(auth),
    ) -> dict[str, Any]:
        from_date_eff, to_date_eff = _resolve_preset(preset, from_date, to_date)
        with connect(db_p) as conn:
            rows, total = queries.list_domains(
                conn,
                search=search,
                source=source,
                rkn=rkn,
                dns=dns,
                brand=brand,
                from_date=from_date_eff,
                to_date=to_date_eff,
                limit=limit,
                offset=offset,
            )
        return {
            "total": total,
            "limit": limit,
            "offset": offset,
            "from": from_date_eff,
            "to": to_date_eff,
            "rows": [dict(r) for r in rows],
        }

    @app.get("/api/stats")
    async def api_stats(_: str = Depends(auth)) -> dict[str, Any]:
        with connect(db_p) as conn:
            s = queries.dashboard_stats(conn)
        return s.__dict__

    @app.get("/export/domains.csv")
    async def export_csv(_: str = Depends(auth)) -> Response:
        """Legacy: полный экспорт всех доменов без фильтров. Сохранён для
        обратной совместимости со ссылкой Export CSV в навбаре. Новый
        фильтруемый экспорт — `GET /export/domains`.
        """
        import csv as csvmod
        import io

        from tgambling.export import CSV_FIELDS, collect_export_rows
        with connect(db_p) as conn:
            rows = collect_export_rows(conn)
        buf = io.StringIO()
        buf.write("\ufeff")  # BOM для Excel
        writer = csvmod.DictWriter(buf, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in CSV_FIELDS})
        return Response(
            content=buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="casino_domains.csv"',
            },
        )

    @app.get("/export/domains")
    async def export_domains_filtered(
        fmt: str = Query("csv", pattern="^(csv|txt)$"),
        content: str = Query("full", pattern="^(full|domains|ips)$"),
        search: str | None = Query(None),
        source: str | None = Query(None),
        rkn: str | None = Query(None),
        dns: str | None = Query(None),
        brand: str | None = Query(None),
        from_date: str | None = Query(None, alias="from"),
        to_date: str | None = Query(None, alias="to"),
        preset: str | None = Query(None),
        sort: str = Query("mention_count_desc"),
        _: str = Depends(auth),
    ) -> Response:
        """Фильтрованный экспорт.

        - ``fmt=csv`` или ``fmt=txt``.
        - ``content=full`` — полная таблица (все поля). Имеет смысл только для csv.
        - ``content=domains`` — только список доменов, по одному на строку.
        - ``content=ips`` — только живые IP-адреса (из DNS A-записей), uniq.
          Подходит для прямого скармливания в ipset/iptables/nginx-blocklist.
        """

        from_date_eff, to_date_eff = _resolve_preset(preset, from_date, to_date)
        with connect(db_p) as conn:
            # Без limit — экспорт всегда полный (с учётом фильтров).
            rows, _total = queries.list_domains(
                conn,
                search=search or None,
                source=source or None,
                rkn=rkn or None,
                dns=dns or None,
                brand=brand or None,
                from_date=from_date_eff,
                to_date=to_date_eff,
                sort=sort,
                limit=1_000_000,
                offset=0,
            )

        media_type, body, suffix = _render_export(rows, fmt=fmt, content=content)
        return Response(
            content=body,
            media_type=media_type,
            headers={
                "Content-Disposition": (
                    f'attachment; filename="casino_{content}_'
                    f'{_filter_tag(rkn, dns, source, brand, preset, from_date_eff, to_date_eff)}'
                    f'.{suffix}"'
                ),
            },
        )

    @app.get("/channels/export")
    async def channels_export(
        fmt: str = Query("csv", pattern="^(csv|txt)$"),
        manual_only: bool = Query(False),
        _: str = Depends(auth),
    ) -> Response:
        """Экспорт списка TG-каналов.

        - ``fmt=csv`` — полная таблица с метаданными.
        - ``fmt=txt`` — по одному @username на строку (для импорта/диффа).
        - ``manual_only=true`` — только вручную добавленные.
        """
        import csv as csvmod
        import io

        where = (
            "WHERE added_by IN ('manual', 'lyzem', 'fwd_graph', 'ct_reverse')"
            if manual_only
            else ""
        )
        with connect(db_p) as conn:
            rows = list(conn.execute(
                f"""
                SELECT c.tg_id, c.username, c.title, c.about, c.participants,
                       c.added_by, c.added_at, c.first_seen_at, c.last_scraped_at,
                       (SELECT COUNT(*) FROM messages m WHERE m.channel_id = c.id) AS message_count,
                       (SELECT COUNT(DISTINCT eu.domain) FROM extracted_urls eu
                          JOIN messages m ON m.id = eu.message_id
                          WHERE m.channel_id = c.id) AS domain_count
                  FROM channels c
                  {where}
                 ORDER BY message_count DESC, c.id DESC
                """
            ))

        if fmt == "txt":
            buf = io.StringIO()
            for r in rows:
                if r["username"]:
                    buf.write(f"@{r['username']}\n")
                else:
                    buf.write(f"# tg_id={r['tg_id']} title={r['title'] or ''}\n")
            tag = "manual" if manual_only else "all"
            return Response(
                content=buf.getvalue(),
                media_type="text/plain; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="channels_{tag}.txt"'},
            )

        fields = [
            "tg_id", "username", "title", "about", "participants",
            "added_by", "added_at", "first_seen_at", "last_scraped_at",
            "message_count", "domain_count",
        ]
        buf = io.StringIO()
        buf.write("\ufeff")
        writer = csvmod.DictWriter(buf, fieldnames=fields)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r[k] for k in fields})
        tag = "manual" if manual_only else "all"
        return Response(
            content=buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="channels_{tag}.csv"'},
        )

    @app.post("/channels/add")
    async def channels_add_route(request: Request, _: str = Depends(auth)) -> Any:
        """Добавить @username (или несколько через пробел/запятую/newline)
        в отслеживаемый список. Поле формы — `targets`.
        """
        import re

        from tgambling.storage import insert_manual_channel

        form = await request.form()
        raw = str(form.get("targets") or "")
        if not raw.strip():
            return JSONResponse({"added": 0, "skipped": 0, "errors": ["empty"]}, status_code=400)

        tokens = re.split(r"[\s,;]+", raw.strip())
        added: list[str] = []
        skipped: list[str] = []
        with connect(db_p) as conn:
            for tok in tokens:
                m = re.match(
                    r"^(?:https?://)?(?:t\.me/|@)?([A-Za-z0-9_]{3,32})/?$", tok.strip()
                )
                if not m:
                    skipped.append(tok)
                    continue
                username = m.group(1)
                insert_manual_channel(
                    conn,
                    tg_id=None,
                    username=username,
                    added_by="manual",
                )
                added.append(username)

        # Если запрос пришёл из HTML-формы — редиректнём обратно на /channels.
        accept = request.headers.get("accept", "")
        if "text/html" in accept:
            from fastapi.responses import RedirectResponse

            return RedirectResponse(url="/channels", status_code=303)

        return JSONResponse({"added": added, "skipped": skipped})

    return app


# ---- helpers (module-level) ---------------------------------------------------


def _render_export(rows: list, *, fmt: str, content: str) -> tuple[str, str, str]:
    """Преобразовать `rows` (из queries.list_domains) в bytes по выбранному формату.

    Возвращает (media_type, body, file_suffix).
    """
    import csv as csvmod
    import io

    if content == "ips":
        # Уникальные IP-адреса из dns_ips (pipe-разделённый список).
        ips: set[str] = set()
        for r in rows:
            raw = r["dns_ips"] or ""
            for ip in raw.split("|"):
                ip = ip.strip()
                if ip:
                    ips.add(ip)
        sorted_ips = sorted(ips, key=lambda s: tuple(int(p) for p in s.split(".") if p.isdigit()))
        if fmt == "csv":
            buf = io.StringIO()
            buf.write("\ufeff")
            buf.write("ip\n")
            for ip in sorted_ips:
                buf.write(ip + "\n")
            return ("text/csv; charset=utf-8", buf.getvalue(), "csv")
        return (
            "text/plain; charset=utf-8",
            "\n".join(sorted_ips) + ("\n" if sorted_ips else ""),
            "txt",
        )

    if content == "domains":
        names = [r["domain"] for r in rows]
        if fmt == "csv":
            buf = io.StringIO()
            buf.write("\ufeff")
            buf.write("domain\n")
            buf.write("\n".join(names) + ("\n" if names else ""))
            return ("text/csv; charset=utf-8", buf.getvalue(), "csv")
        return (
            "text/plain; charset=utf-8",
            "\n".join(names) + ("\n" if names else ""),
            "txt",
        )

    # content == "full"
    fields = [
        "domain", "brand_hint", "source", "mention_count",
        "rkn_blocked", "rkn_reason", "rkn_checked_at",
        "dns_status", "dns_ips", "dns_checked_at",
        "first_seen_at", "last_seen_at",
    ]
    if fmt == "csv":
        buf = io.StringIO()
        buf.write("\ufeff")
        writer = csvmod.DictWriter(buf, fieldnames=fields)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r[k] if k in r.keys() else "" for k in fields})
        return ("text/csv; charset=utf-8", buf.getvalue(), "csv")

    # full + txt — TSV-подобный плоский формат (для grep'абельных дампов).
    buf = io.StringIO()
    buf.write("\t".join(fields) + "\n")
    for r in rows:
        buf.write("\t".join(str(r[k] if k in r.keys() else "") for k in fields) + "\n")
    return ("text/plain; charset=utf-8", buf.getvalue(), "txt")


def _filter_tag(
    rkn: str | None,
    dns: str | None,
    source: str | None,
    brand: str | None,
    preset: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> str:
    parts = []
    if source:
        parts.append(f"src-{source}")
    if rkn:
        parts.append(f"rkn-{rkn}")
    if dns:
        parts.append(f"dns-{dns}")
    if brand:
        parts.append(f"brand-{brand}")
    if preset:
        parts.append(f"period-{preset}")
    elif from_date or to_date:
        parts.append(f"from-{from_date or ''}-to-{to_date or ''}")
    return "_".join(parts) if parts else "all"


def _resolve_preset(
    preset: str | None,
    from_date: str | None,
    to_date: str | None,
) -> tuple[str | None, str | None]:
    """Преобразовать preset в (from_date, to_date).

    `preset` приоритетнее явных from/to. Список: ``24h`` | ``7d`` |
    ``30d`` | ``90d`` | ``all`` (=> оба None).
    """
    from datetime import UTC, datetime, timedelta

    if not preset:
        return from_date, to_date
    if preset == "all":
        return None, None
    deltas = {"24h": timedelta(days=1), "7d": timedelta(days=7),
              "30d": timedelta(days=30), "90d": timedelta(days=90)}
    if preset not in deltas:
        return from_date, to_date
    cutoff = datetime.now(UTC) - deltas[preset]
    return cutoff.strftime("%Y-%m-%dT%H:%M:%S+00:00"), None
