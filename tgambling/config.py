"""Загрузка конфигурации из окружения и YAML-файла со seed-брендами."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from dotenv import load_dotenv

# Корень проекта (TGambling/), независимо от того, откуда запущена команда.
ROOT_DIR = Path(__file__).resolve().parent.parent

# Подхватываем .env из корня, если он есть. Игнорируем отсутствие — это OK
# для тестов и оффлайн-режима, где TG-креды не нужны.
load_dotenv(ROOT_DIR / ".env")


@dataclass(frozen=True)
class Brand:
    """Один бренд казино + список поисковых запросов для него."""

    name: str
    queries: list[str]


@dataclass(frozen=True)
class Seeds:
    """Содержимое seed_brands.yml."""

    brands: list[Brand]
    generic_keywords: list[str] = field(default_factory=list)

    def all_queries(self) -> list[tuple[str, str]]:
        """Развёрнутый список `(brand_name, query)`. Удобно итерировать в краулере."""
        return [(b.name, q) for b in self.brands for q in b.queries]


@dataclass(frozen=True)
class Config:
    """Полная конфигурация рантайма. Создаётся через `Config.load()`."""

    # Telegram — fallback креды для session-формата (НЕ для tdata: там
    # opentele берёт официальный TelegramDesktop API из самого tdata).
    tg_api_id: int | None
    tg_api_hash: str | None
    tg_phone: str | None
    tg_session_name: str

    # Корень папки с аккаунтами на ФС. Структура:
    #   accounts/<name>/tdata/<...desktop files...>
    accounts_root: Path

    # Crawler
    messages_per_channel: int
    channels_per_query: int
    request_delay_sec: float

    # Storage
    db_path: Path

    # Seeds
    seeds_path: Path
    seeds: Seeds

    # Logging
    log_level: str

    @classmethod
    def load(cls) -> Config:
        api_id_raw = os.getenv("TG_API_ID", "").strip()
        tg_api_id = int(api_id_raw) if api_id_raw.isdigit() else None
        tg_api_hash = os.getenv("TG_API_HASH") or None
        tg_phone = os.getenv("TG_PHONE") or None
        tg_session_name = os.getenv("TG_SESSION_NAME", "tgambling")

        messages_per_channel = int(os.getenv("MESSAGES_PER_CHANNEL", "200"))
        channels_per_query = int(os.getenv("CHANNELS_PER_QUERY", "20"))
        request_delay_sec = float(os.getenv("REQUEST_DELAY_SEC", "2.0"))

        db_path = _resolve_path(os.getenv("DB_PATH", "data/runtime/tgambling.db"))
        seeds_path = _resolve_path(os.getenv("SEEDS_PATH", "data/seed_brands.yml"))
        accounts_root = _resolve_path(os.getenv("ACCOUNTS_ROOT", "accounts"))

        seeds = _load_seeds(seeds_path)

        return cls(
            tg_api_id=tg_api_id,
            tg_api_hash=tg_api_hash,
            tg_phone=tg_phone,
            tg_session_name=tg_session_name,
            messages_per_channel=messages_per_channel,
            channels_per_query=channels_per_query,
            request_delay_sec=request_delay_sec,
            db_path=db_path,
            seeds_path=seeds_path,
            seeds=seeds,
            accounts_root=accounts_root,
            log_level=os.getenv("LOG_LEVEL", "INFO"),
        )

    def has_telegram_credentials(self) -> bool:
        return bool(self.tg_api_id and self.tg_api_hash and self.tg_phone)


def _resolve_path(value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else (ROOT_DIR / p).resolve()


def _load_seeds(path: Path) -> Seeds:
    if not path.exists():
        raise FileNotFoundError(
            f"Seeds file not found at {path}. Expected YAML with `brands:` list."
        )
    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    brands_raw = raw.get("brands") or []
    brands = [
        Brand(name=str(b["name"]), queries=[str(q) for q in (b.get("queries") or [])])
        for b in brands_raw
        if b.get("name")
    ]
    generic = [str(k) for k in (raw.get("generic_keywords") or [])]
    return Seeds(brands=brands, generic_keywords=generic)
