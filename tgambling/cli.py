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


@cli.command("lyzem-discover")
@click.option(
    "--brand",
    "brands",
    multiple=True,
    help="Какой бренд из seed_brands.yml использовать. Можно несколько; "
    "по умолчанию — все.",
)
@click.option(
    "--query",
    "extra_queries",
    multiple=True,
    help="Дополнительные query-строки (не из seed-файла).",
)
@click.option(
    "--limit-per-query",
    type=int,
    default=50,
    show_default=True,
    help="Сколько уникальных каналов взять на один query.",
)
@click.option(
    "--max-pages",
    type=int,
    default=4,
    show_default=True,
    help="Сколько страниц Lyzem пролистать на один query (по 25 результатов).",
)
@click.option(
    "--delay",
    type=float,
    default=1.5,
    show_default=True,
    help="Пауза между запросами, сек (rate-limit вежливости).",
)
@click.option(
    "--channels-only",
    is_flag=True,
    help="Только TG-channels (без групп). По умолчанию — и каналы, и группы.",
)
def lyzem_discover(
    brands: tuple[str, ...],
    extra_queries: tuple[str, ...],
    limit_per_query: int,
    max_pages: int,
    delay: float,
    channels_only: bool,
) -> None:
    """Discovery через Lyzem.com — публичный TG-search.

    Бесплатная альтернатива TGStat. Lyzem индексирует каналы/группы по
    заглавиям, описаниям и сообщениям; мы дёргаем его HTML-поиском по
    brand-query'ям из seed-файла и складываем найденные @username'ы в БД
    как `added_by='lyzem'`. Pipeline (через Telethon) на следующем
    `tgambling crawl` автоматически их подхватит и проскрейпит full-history.

    Примеры:

      tgambling lyzem-discover
      tgambling lyzem-discover --brand vavada --brand 1win
      tgambling lyzem-discover --query "casino bonus" --query "888starz"
      tgambling lyzem-discover --channels-only --limit-per-query 100
    """
    from tgambling.discovery.lyzem_runner import run_lyzem_discover

    config = Config.load()

    queries: list[tuple[str, str]] = []
    all_brand_queries = list(config.seeds.all_queries())
    if brands:
        wanted = {b.lower() for b in brands}
        queries.extend(
            (b, q) for b, q in all_brand_queries if b.lower() in wanted
        )
    elif not extra_queries:
        queries = all_brand_queries
    for q in extra_queries:
        queries.append(("(adhoc)", q))

    if not queries:
        click.echo("Нет ни одного query — нечего искать. "
                   "Передайте --brand/--query или проверьте seed_brands.yml.")
        return

    types = ("channel",) if channels_only else ("channel", "group")
    click.echo(f"Lyzem discovery: {len(queries)} queries, types={types}")

    stats = asyncio.run(
        run_lyzem_discover(
            db_path=config.db_path,
            queries=queries,
            config=config,
            limit_per_query=limit_per_query,
            max_pages=max_pages,
            delay_sec=delay,
            types=types,
        )
    )
    click.echo("--- lyzem-discover complete ---")
    click.echo(f"queries run:        {stats.queries_run}")
    click.echo(f"raw results:        {stats.raw_results}")
    click.echo(f"unique usernames:   {stats.unique_usernames}")
    click.echo(f"inserted (new):     {stats.inserted}")
    click.echo(f"skipped (existing): {stats.skipped_existing}")
    if stats.failed_queries:
        click.echo(f"failed queries:     {len(stats.failed_queries)}")
        for q in stats.failed_queries[:10]:
            click.echo(f"  ! {q}")


@cli.command("rkn-mine")
@click.option(
    "--out-dir",
    type=click.Path(file_okay=False),
    default="data/exports/rkn_mine",
    show_default=True,
    help="Куда писать output-файлы (csv + 2 yaml).",
)
@click.option(
    "--min-count",
    type=int,
    default=20,
    show_default=True,
    help=(
        "Минимальное количество доменов в РКН на бренд, чтобы предложить "
        "его как новый seed-entry."
    ),
)
def rkn_mine(out_dir: str, min_count: int) -> None:
    """Mining корпуса РКН: новые казино-бренды + паттерны именования.

    Качаем свежий дамп РКН (6h cache), сканируем все ~982К доменов,
    фильтруем те, что прошли substring-словарь казино-брендов. На выходе
    три файла в `out-dir`:

      - rkn_gambling_domains.csv — все казино-домены из РКН с
        inferred-брендом и matched-keyword'ом.
      - rkn_brand_keywords.yml — какие бренды РЕАЛЬНО есть в РКН но
        не в нашем seed_brands.yml + горячие unknown-stem'ы для review.
      - rkn_domain_patterns.yml — частотный анализ TLD/стемов по
        брендам (готовые keyword'ы для CT-monitoring).

    Это сугубо аналитика — никаких записей в `channels`/`domains`.
    Решение «добавить ли бренд в seed» остаётся за человеком.
    """
    from tgambling.discovery.rkn_mine import propose_new_brand_keywords, run_rkn_mine

    config = Config.load()
    out = Path(out_dir)
    seed_path = Path("data/seed_brands.yml")

    click.echo(f"Mining RKN dump (cache_dir={config.db_path.parent})...")
    stats, paths = run_rkn_mine(
        cache_dir=config.db_path.parent,
        out_dir=out,
        seed_brands_path=seed_path,
    )
    click.echo("--- rkn-mine complete ---")
    click.echo(f"  rkn total scanned:  {stats.rkn_total}")
    click.echo(f"  matched domains:    {stats.matched}")
    click.echo(f"  unique brands:      {len(stats.by_brand)}")
    click.echo("--- top-15 brands by domain count in RKN ---")
    for brand, count in stats.by_brand.most_common(15):
        click.echo(f"  {count:>5}  {brand}")

    new_brands, hot_unknown = propose_new_brand_keywords(
        stats, seed_path, min_count=min_count,
    )
    if new_brands:
        click.echo(f"--- NEW brands (not in seed_brands.yml, ≥{min_count}) ---")
        for b in new_brands[:30]:
            click.echo(f"  + {stats.by_brand[b]:>5}  {b}")
    if hot_unknown:
        click.echo(f"--- hot UNKNOWN stems for manual review (≥{min_count}) ---")
        for stem, count in hot_unknown[:20]:
            click.echo(f"    {count:>5}  {stem}")

    click.echo("--- files written ---")
    for label, p in paths.items():
        click.echo(f"  {label:<10}  {p}")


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
    help="Куда писать файл.",
)
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["csv", "txt"]),
    default="csv",
    show_default=True,
    help="Формат файла. csv — для Excel/grep, txt — плоский список.",
)
@click.option(
    "--content",
    type=click.Choice(["full", "domains", "ips"]),
    default="full",
    show_default=True,
    help="Что выгрузить: full = все поля, domains = только имена, ips = IP-адреса.",
)
@click.option("--search", default=None, help="Поиск по подстроке в имени домена.")
@click.option("--source", default=None, help="Фильтр по source: tg|ct|both|orphan (tg вкл. tg+ct).")
@click.option("--rkn", default=None, help="Фильтр по RKN: yes|no|unknown.")
@click.option("--dns", default=None, help="Фильтр по DNS: alive|dead|unknown.")
@click.option("--brand", default=None, help="Фильтр по brand_hint (например 1win).")
@click.option("--from", "from_date", default=None,
              help="Домены, впервые найденные НЕ РАНЬШЕ даты (ISO YYYY-MM-DD).")
@click.option("--to",   "to_date",   default=None,
              help="Домены, впервые найденные СТРОГО ДО даты (ISO YYYY-MM-DD).")
@click.option("--preset", default=None,
              type=click.Choice(["24h", "7d", "30d", "90d", "all"]),
              help="Быстрый выбор периода (переписывает --from/--to).")
def export(
    out: str,
    fmt: str,
    content: str,
    search: str | None,
    source: str | None,
    rkn: str | None,
    dns: str | None,
    brand: str | None,
    from_date: str | None,
    to_date: str | None,
    preset: str | None,
) -> None:
    """Экспортировать корпус доменов в CSV/TXT с фильтрами.

    Примеры:

      tgambling export                              # все домены, CSV full
      tgambling export --content ips --format txt --out ips.txt
      tgambling export --rkn no --dns alive --out threats.csv
      tgambling export --brand 1win --content domains --format txt
      tgambling export --preset 7d                  # найдены за посл. 7 дней
      tgambling export --from 2026-04-01 --to 2026-05-01
      tgambling export --source tg --rkn no --out tg_threats.csv
    """
    from tgambling.web.app import _render_export, _resolve_preset
    from tgambling.web.queries import list_domains

    config = Config.load()
    init_db(config.db_path)
    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    from_date_eff, to_date_eff = _resolve_preset(preset, from_date, to_date)

    # Если все фильтры пустые и формат «csv full» — используем
    # legacy-экспорт (с brand_hint/sources/ct_keyword/etc.) для
    # обратной совместимости.
    legacy = (
        fmt == "csv"
        and content == "full"
        and not any([search, source, rkn, dns, brand,
                     from_date_eff, to_date_eff])
    )
    if legacy:
        with connect(config.db_path) as conn:
            rows = collect_export_rows(conn)
        write_csv(rows, out_path)
        stats = summary_stats(rows)
        click.echo(f"Exported {stats['total']} domains → {out_path}")
        click.echo("--- by source ---")
        for src, n in sorted(stats["by_source"].items(), key=lambda x: (-x[1], x[0])):  # type: ignore[arg-type, union-attr]
            click.echo(f"  {n:>4}  {src}")
        click.echo("--- by brand_hint ---")
        for b, n in sorted(stats["by_brand"].items(), key=lambda x: (-x[1], x[0])):  # type: ignore[arg-type, union-attr]
            click.echo(f"  {n:>4}  {b}")
        return

    with connect(config.db_path) as conn:
        rows, total = list_domains(
            conn,
            search=search,
            source=source,
            rkn=rkn,
            dns=dns,
            brand=brand,
            from_date=from_date_eff,
            to_date=to_date_eff,
            limit=1_000_000,
            offset=0,
        )
    _media, body, suffix = _render_export(rows, fmt=fmt, content=content)
    # Если расширение out не совпадает с реальным форматом — добавим суффикс.
    if not str(out_path).endswith(f".{suffix}"):
        out_path = out_path.with_suffix(f".{suffix}")
    out_path.write_text(body, encoding="utf-8")
    click.echo(
        f"Exported {total} domains (content={content}, fmt={fmt}) → {out_path}"
    )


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


@cli.group()
def channels() -> None:
    """Управление каналами (сводка, добавление вручную, экспорт)."""


@channels.command("list")
def channels_list_cmd() -> None:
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


@channels.command("add")
@click.argument("targets", nargs=-1, required=True)
@click.option("--title", default=None, help="Опциональный человекочитаемый title.")
@click.option(
    "--no-resolve",
    is_flag=True,
    help="Не пытаться сразу резолвить @username через TG — добавить только в БД.",
)
def channels_add_cmd(targets: tuple[str, ...], title: str | None, no_resolve: bool) -> None:
    """Добавить TG-канал(ы) в отслеживаемый список вручную.

    TARGETS — список @username или ссылок t.me/<name>. Поддерживается несколько
    аргументов за один вызов. Каналы помечаются как `added_by='manual'` и
    pipeline будет автоматически их скрейпить при следующем `tgambling crawl`.

    Пример:
        tgambling channels add @casino_promo @vavada_official
        tgambling channels add https://t.me/some_channel
    """
    import re

    from tgambling.storage import insert_manual_channel

    config = Config.load()
    init_db(config.db_path)

    added = 0
    skipped = 0
    with connect(config.db_path) as conn:
        for target in targets:
            # Нормализуем: t.me/<name> или @<name> → <name>
            m = re.match(r"^(?:https?://)?(?:t\.me/|@)?([A-Za-z0-9_]{3,32})/?$", target.strip())
            if not m:
                click.echo(f"  ! пропускаю {target!r}: не похоже на @username/t.me-ссылку")
                skipped += 1
                continue
            username = m.group(1)
            row_id = insert_manual_channel(
                conn,
                tg_id=None,
                username=username,
                title=title,
                added_by="manual",
            )
            click.echo(f"  + @{username} (channels.id={row_id})")
            added += 1

    click.echo(f"\nadded: {added}, skipped: {skipped}.")
    if not no_resolve and added > 0:
        click.echo(
            "Подсказка: реальный TG-id и метаданные подтянутся при следующем "
            "`tgambling crawl` через рабочий аккаунт из пула."
        )


@channels.command("export")
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["csv", "txt"]),
    default="csv",
    show_default=True,
)
@click.option(
    "--out",
    type=click.Path(dir_okay=False, writable=True),
    default="data/exports/channels.csv",
    show_default=True,
)
@click.option(
    "--manual-only",
    is_flag=True,
    help="Только manual/fwd_graph/ct_reverse каналы.",
)
def channels_export_cmd(fmt: str, out: str, manual_only: bool) -> None:
    """Экспорт списка каналов в CSV (с метаданными) или TXT (только @usernames)."""
    import csv

    config = Config.load()
    init_db(config.db_path)

    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    where = (
        "WHERE added_by IN ('manual', 'lyzem', 'fwd_graph', 'ct_reverse')"
        if manual_only
        else ""
    )

    with connect(config.db_path) as conn:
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
        # Один @username на строку (или t.me-ссылка если username пустой).
        with out_path.open("w", encoding="utf-8") as f:
            for r in rows:
                if r["username"]:
                    f.write(f"@{r['username']}\n")
                else:
                    f.write(f"# tg_id={r['tg_id']} {r['title'] or ''}\n")
    else:
        fields = [
            "tg_id", "username", "title", "about", "participants",
            "added_by", "added_at", "first_seen_at", "last_scraped_at",
            "message_count", "domain_count",
        ]
        with out_path.open("w", encoding="utf-8", newline="") as f:
            f.write("\ufeff")  # BOM для Excel
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            for r in rows:
                writer.writerow({k: r[k] for k in fields})

    click.echo(f"Exported {len(rows)} channels → {out_path}")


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
