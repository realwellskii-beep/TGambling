"""CLI: `tgambling crawl | channels | domains`."""

from __future__ import annotations

import logging
from pathlib import Path

import click

from tgambling.config import Config
from tgambling.pipeline import run_crawl_sync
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
    click.echo(f"DB initialized at {config.db_path}")


if __name__ == "__main__":
    logging.basicConfig(level="INFO")
    cli()
