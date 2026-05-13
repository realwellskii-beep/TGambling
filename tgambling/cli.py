"""CLI: `tgambling crawl | channels | domains | accounts`."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import click

from tgambling.accounts.base import AccountConfig, AccountFormat
from tgambling.accounts.manager import AccountManager
from tgambling.config import Config
from tgambling.discovery.ct_logs import DEFAULT_KEYWORDS
from tgambling.discovery.ct_runner import run_ct_poll
from tgambling.export import collect_export_rows, summary_stats, write_csv
from tgambling.pipeline import run_crawl_sync
from tgambling.resolve.runner import run_resolve
from tgambling.storage import channels_overview, connect, init_db, top_domains


@click.group()
def cli() -> None:
    """TGambling — обнаружение казино-каналов и зеркал в Telegram."""


@cli.command()
@click.option(
    "--mode",
    type=click.Choice(["telethon", "fixture"]),
    default="telethon",
    show_default=True,
    help="Источник данных. `fixture` — оффлайн-тест без TG-креденшелов.",
)
@click.option(
    "--fixture",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Путь к JSON-фикстуре (только для --mode fixture).",
)
def crawl(mode: str, fixture: Path | None) -> None:
    """Запустить один полный проход по seed-брендам."""
    stats = run_crawl_sync(mode=mode, fixture_path=fixture)
    click.echo("--- crawl complete ---")
    click.echo(f"queries run:        {stats.queries_run}")
    click.echo(f"channels found:     {stats.channels_found}")
    click.echo(f"channels scraped:   {stats.channels_scraped}")
    click.echo(f"messages ingested:  {stats.messages_ingested}")
    click.echo(f"urls extracted:     {stats.urls_extracted}")


@cli.command()
@click.option("--limit", type=int, default=200, show_default=True, help="Сколько URL за запуск.")
@click.option("--concurrency", type=int, default=5, show_default=True)
@click.option(
    "--timeout",
    type=float,
    default=10.0,
    show_default=True,
    help="Таймаут на один редирект-хоп, сек.",
)
@click.option(
    "--max-hops",
    type=int,
    default=5,
    show_default=True,
    help="Сколько последовательных редиректов разматывать.",
)
@click.option(
    "--use-pool-proxies/--no-pool-proxies",
    default=True,
    show_default=True,
    help="Брать прокси случайно из активных аккаунтов пула.",
)
def resolve(
    limit: int,
    concurrency: int,
    timeout: float,
    max_hops: int,
    use_pool_proxies: bool,
) -> None:
    """Размотать сокращалки (bit.ly, clck.ru, …) до финального домена."""
    config = Config.load()
    proxies: list[str] = []
    if use_pool_proxies:
        init_db(config.db_path)
        with connect(config.db_path) as conn:
            rows = conn.execute(
                "SELECT proxy_uri FROM accounts "
                "WHERE status='active' AND proxy_uri IS NOT NULL"
            ).fetchall()
        proxies = [r[0] for r in rows]
        click.echo(f"Using {len(proxies)} pool proxies for resolve.")

    stats = asyncio.run(
        run_resolve(
            db_path=config.db_path,
            proxies=proxies or None,
            limit=limit,
            concurrency=concurrency,
            timeout_sec=timeout,
            max_hops=max_hops,
        )
    )
    click.echo("--- resolve complete ---")
    click.echo(f"fetched:       {stats.fetched}")
    click.echo(f"ok:            {stats.ok}")
    click.echo(f"err_timeout:   {stats.err_timeout}")
    click.echo(f"err_status:    {stats.err_status}")
    click.echo(f"err_loop:      {stats.err_loop}")
    click.echo(f"err_other:     {stats.err_other}")
    click.echo(f"new_domains:   {len(stats.new_domains)}")
    if stats.new_domains:
        for d in sorted(stats.new_domains):
            click.echo(f"  + {d}")


@cli.command("ct-poll")
@click.option(
    "--keyword",
    "-k",
    "keywords",
    multiple=True,
    help=(
        "Брендовый keyword (LIKE %KEYWORD% на crt.sh). Можно несколько; "
        "по умолчанию — встроенный список из 17 брендов."
    ),
)
@click.option(
    "--delay",
    type=float,
    default=2.0,
    show_default=True,
    help="Пауза между запросами к crt.sh, сек (вежливое ограничение).",
)
@click.option(
    "--timeout",
    type=float,
    default=60.0,
    show_default=True,
    help="Таймаут на один HTTP-запрос к crt.sh, сек.",
)
def ct_poll(keywords: tuple[str, ...], delay: float, timeout: float) -> None:
    """Спулить crt.sh — новые SSL-сертификаты по казино-keyword'ам."""
    config = Config.load()
    kws = list(keywords) if keywords else list(DEFAULT_KEYWORDS)
    click.echo(f"Polling crt.sh for {len(kws)} keywords: {', '.join(kws)}")
    stats = asyncio.run(
        run_ct_poll(
            db_path=config.db_path,
            keywords=kws,
            delay_between_sec=delay,
            timeout_sec=timeout,
        )
    )
    click.echo("--- ct-poll complete ---")
    click.echo(f"keywords queried:  {stats.keywords}")
    click.echo(f"certificates seen: {stats.certs_total}")
    click.echo(f"certificates new:  {stats.certs_new}")
    click.echo(f"domains new:       {stats.domains_new}")
    if stats.new_domains:
        click.echo("--- new domains ---")
        for d in sorted(stats.new_domains):
            click.echo(f"  + {d}")


@cli.command("rkn-check")
def rkn_check() -> None:
    """Проверить наши домены против реестра zapret-info/z-i.

    Скачивает свежий dump.csv.gz (кеш 6 часов), сверяет с таблицей `domains`,
    обновляет колонки rkn_blocked / rkn_reason / rkn_checked_at.
    """
    from tgambling.discovery.rkn import run_rkn_check

    config = Config.load()
    init_db(config.db_path)
    stats = run_rkn_check(db_path=config.db_path, cache_dir=config.db_path.parent)
    click.echo(
        f"rkn-check: total={stats.total}, blocked={stats.blocked}, "
        f"updated={stats.updated}"
    )


@cli.command("dns-check")
@click.option("--concurrency", type=int, default=50, show_default=True)
@click.option("--limit", type=int, default=None, help="Сколько доменов проверить (None = все)")
def dns_check(concurrency: int, limit: int | None) -> None:
    """Прорезолвить все домены и обновить колонки dns_status / dns_ips."""
    import asyncio

    from tgambling.discovery.dns_check import run_dns_check

    config = Config.load()
    init_db(config.db_path)
    stats = asyncio.run(
        run_dns_check(db_path=config.db_path, concurrency=concurrency, limit=limit)
    )
    click.echo(
        f"dns-check: total={stats.total}, alive={stats.alive}, "
        f"nxdomain={stats.nxdomain}, no_a_record={stats.no_a_record}, "
        f"timeout={stats.timeout}, err={stats.err}"
    )


@cli.command()
@click.option("--host", default="0.0.0.0", show_default=True)
@click.option("--port", type=int, default=8080, show_default=True)
@click.option("--reload", is_flag=True, help="Авто-перезагрузка при изменениях (dev).")
def web(host: str, port: int, reload: bool) -> None:
    """Запустить web-UI (FastAPI + uvicorn).

    Auth: задайте `WEB_USER` и `WEB_PASS` в env для basic-auth.
    Без них UI открыт (только для localhost).
    """
    import uvicorn

    if reload:
        uvicorn.run("tgambling.web.app:create_app", factory=True, host=host, port=port, reload=True)
    else:
        from tgambling.web.app import create_app

        uvicorn.run(create_app(), host=host, port=port)


@cli.command()
@click.option(
    "--out",
    type=click.Path(dir_okay=False, writable=True),
    default="data/exports/casino_domains.csv",
    show_default=True,
    help="Куда писать CSV.",
)
def export(out: str) -> None:
    """Экспортировать накопленный корпус доменов в CSV.

    Поля: domain, brand_hint, sources (tg+tg_resolved+ct), mention_count,
    ct_keyword, first_resolved_url, first_seen_at, last_seen_at.
    """
    config = Config.load()
    init_db(config.db_path)
    out_path = Path(out)
    with connect(config.db_path) as conn:
        rows = collect_export_rows(conn)
    write_csv(rows, out_path)
    stats = summary_stats(rows)
    click.echo(f"Exported {stats['total']} domains → {out_path}")
    click.echo("--- by source ---")
    for src, n in sorted(stats["by_source"].items(), key=lambda x: (-x[1], x[0])):  # type: ignore[arg-type, union-attr]
        click.echo(f"  {n:>4}  {src}")
    click.echo("--- by brand_hint ---")
    for brand, n in sorted(stats["by_brand"].items(), key=lambda x: (-x[1], x[0])):  # type: ignore[arg-type, union-attr]
        click.echo(f"  {n:>4}  {brand}")


@cli.command()
@click.option("--limit", type=int, default=50, show_default=True)
def domains(limit: int) -> None:
    """Топ доменов по упоминаниям."""
    config = Config.load()
    init_db(config.db_path)
    with connect(config.db_path) as conn:
        rows = top_domains(conn, limit=limit)
    if not rows:
        click.echo("(no domains yet — run `tgambling crawl` first)")
        return
    click.echo(f"{'mentions':>8}  {'first_seen':<25}  domain")
    for r in rows:
        click.echo(f"{r['mention_count']:>8}  {r['first_seen_at']:<25}  {r['domain']}")


@cli.command()
def channels() -> None:
    """Сводка по найденным каналам (отсортировано по числу уникальных доменов)."""
    config = Config.load()
    init_db(config.db_path)
    with connect(config.db_path) as conn:
        rows = channels_overview(conn)
    if not rows:
        click.echo("(no channels yet — run `tgambling crawl` first)")
        return
    click.echo(
        f"{'tg_id':>12}  {'msgs':>5}  {'doms':>5}  {'subs':>8}  {'username':<25}  brands"
    )
    for r in rows:
        click.echo(
            f"{r['tg_id']:>12}  "
            f"{r['n_messages']:>5}  "
            f"{r['n_domains']:>5}  "
            f"{(r['participants'] or 0):>8}  "
            f"{(r['username'] or '-'):<25}  "
            f"{r['brands'] or '-'}"
        )


@cli.command()
def init() -> None:
    """Создать схему БД (идемпотентно)."""
    config = Config.load()
    init_db(config.db_path)
    AccountManager(config.db_path)  # инициализирует таблицы accounts
    click.echo(f"DB initialized at {config.db_path}")


# ---------------- accounts ----------------


@cli.group()
def accounts() -> None:
    """Управление пулом TG-аккаунтов (tdata / session)."""


@accounts.command("add")
@click.option("--name", required=True, help="Уникальное имя аккаунта в пуле.")
@click.option(
    "--tdata",
    "tdata_path",
    type=click.Path(exists=True, file_okay=False, dir_okay=True, path_type=Path),
    help="Папка tdata (Telegram Desktop).",
)
@click.option(
    "--session",
    "session_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Файл .session (Telethon-формат). Альтернатива --tdata.",
)
@click.option("--proxy", "proxy_uri", default=None, help="SOCKS5/HTTP proxy URI.")
@click.option(
    "--proxy-change-url",
    default=None,
    help=(
        "Опционально: HTTP-эндпоинт мобильного прокси (iproxy.online / "
        "mobileproxy.space) для смены IP при PeerFloodError. Для static "
        "residential прокси НЕ нужно — IP закреплён за аккаунтом."
    ),
)
@click.option("--daily-searches", type=int, default=150, show_default=True)
@click.option("--daily-channels", type=int, default=100, show_default=True)
@click.option("--daily-messages", type=int, default=5000, show_default=True)
def accounts_add(
    name: str,
    tdata_path: Path | None,
    session_path: Path | None,
    proxy_uri: str | None,
    proxy_change_url: str | None,
    daily_searches: int,
    daily_channels: int,
    daily_messages: int,
) -> None:
    """Зарегистрировать аккаунт в пуле.

    Реально не открывает Telegram-соединение — только пишет конфиг в БД.
    Авторизация проверится при первом `tgambling crawl --mode telethon`.

    Пример:
      tgambling accounts add --name acc01 --tdata accounts/acc01/tdata \\
          --proxy socks5://user:pass@proxy.iproxy.online:7000 \\
          --proxy-change-url 'https://api.iproxy.online/v1/changeIP?key=K&portId=P'
    """
    if (tdata_path is None) == (session_path is None):
        raise click.BadParameter("Either --tdata or --session must be specified (not both).")

    if tdata_path:
        fmt = AccountFormat.TDATA
        sess = tdata_path
    else:
        fmt = AccountFormat.SESSION
        sess = session_path  # type: ignore[assignment]

    cfg = AccountConfig(
        name=name,
        format=fmt,
        session_path=sess,
        proxy_uri=proxy_uri,
        proxy_change_url=proxy_change_url,
        daily_searches=daily_searches,
        daily_channels_joined=daily_channels,
        daily_messages_read=daily_messages,
    )
    mgr = AccountManager(Config.load().db_path)
    mgr.register(cfg)
    click.echo(f"Account {name!r} registered ({fmt.value}, proxy={proxy_uri or 'none'}).")


@accounts.command("list")
def accounts_list() -> None:
    """Сводка по аккаунтам пула."""
    mgr = AccountManager(Config.load().db_path)
    rows = mgr.list_accounts()
    if not rows:
        click.echo("(no accounts yet — see `tgambling accounts add --help`)")
        return
    click.echo(
        f"{'name':<16} {'fmt':<8} {'status':<14} "
        f"{'srch':>5} {'join':>5} {'read':>6} "
        f"{'softban':>7} {'cooldown_until':<20} proxy"
    )
    for r in rows:
        click.echo(
            f"{r['name']:<16} {r['format']:<8} {r['status']:<14} "
            f"{r['searches_today']:>5} {r['channels_today']:>5} {r['messages_today']:>6} "
            f"{r['soft_ban_count']:>7} "
            f"{(r['cooldown_until'] or '-'):<20} "
            f"{r['proxy_uri'] or 'none'}"
        )


@accounts.command("test")
@click.option("--name", required=True, help="Имя аккаунта в пуле.")
def accounts_test(name: str) -> None:
    """Проверить, что аккаунт грузится, авторизован и видит свой профиль.

    Берёт конфиг из БД, поднимает клиент через loader, печатает
    `(@username, user_id)` и отключается. Полезно сразу после
    `accounts add` чтобы убедиться, что tdata валидный и прокси работает.
    """
    from tgambling.accounts.loader import load_account_client

    config = Config.load()
    mgr = AccountManager(config.db_path)
    rows = [r for r in mgr.list_accounts() if r["name"] == name]
    if not rows:
        raise click.ClickException(f"Account {name!r} not found in pool.")
    row = rows[0]
    cfg = AccountConfig(
        name=row["name"],
        format=AccountFormat(row["format"]),
        session_path=Path(row["session_path"]),
        proxy_uri=row["proxy_uri"],
        proxy_change_url=row["proxy_change_url"],
    )

    async def _check() -> None:
        client = await load_account_client(
            cfg,
            fallback_api_id=config.tg_api_id,
            fallback_api_hash=config.tg_api_hash,
        )
        try:
            me = await client.get_me()
            click.echo(f"OK: @{getattr(me, 'username', None)} (id={me.id}, name={me.first_name!r})")
        finally:
            await client.disconnect()

    asyncio.run(_check())


if __name__ == "__main__":
    logging.basicConfig(level="INFO")
    cli()
