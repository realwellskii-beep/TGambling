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

import logging
import os
import secrets
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, Response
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

    security = HTTPBasic()

    def _check(creds: HTTPBasicCredentials = Depends(security)) -> str:
        ok_u = secrets.compare_digest(creds.username, user)
        ok_p = secrets.compare_digest(creds.password, password)
        if not (ok_u and ok_p):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid credentials",
                headers={"WWW-Authenticate": "Basic"},
            )
        return creds.username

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
        sort: str = Query("mention_count_desc"),
        page: int = Query(1, ge=1),
        per_page: int = Query(50, ge=10, le=500),
        _: str = Depends(auth),
    ) -> Any:
        offset = (page - 1) * per_page
        with connect(db_p) as conn:
            rows, total = queries.list_domains(
                conn,
                search=search or None,
                source=source or None,
                rkn=rkn or None,
                dns=dns or None,
                brand=brand or None,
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
        limit: int = Query(100, ge=1, le=2000),
        offset: int = Query(0, ge=0),
        _: str = Depends(auth),
    ) -> dict[str, Any]:
        with connect(db_p) as conn:
            rows, total = queries.list_domains(
                conn,
                search=search,
                source=source,
                rkn=rkn,
                dns=dns,
                brand=brand,
                limit=limit,
                offset=offset,
            )
        return {
            "total": total,
            "limit": limit,
            "offset": offset,
            "rows": [dict(r) for r in rows],
        }

    @app.get("/api/stats")
    async def api_stats(_: str = Depends(auth)) -> dict[str, Any]:
        with connect(db_p) as conn:
            s = queries.dashboard_stats(conn)
        return s.__dict__

    @app.get("/export/domains.csv")
    async def export_csv(_: str = Depends(auth)) -> Response:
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

    return app
