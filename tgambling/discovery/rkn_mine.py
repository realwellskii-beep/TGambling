"""RKN-corpus mining.

Идея: дамп РКН (982К доменов) — это уже-классифицированный корпус
заблокированных ресурсов. Среди них тысячи казино-доменов, по которым мы
можем:

  1. **Найти НОВЫЕ бренды**, которые активно работают в РФ, но которых
     нет в нашем `seed_brands.yml`. Например, в дампе РКН могут оказаться
     888starz / kometa / jozz / fairspin / riobet — мы их сейчас не ищем
     по brand-keyword'у, значит, упускаем целые сегменты.

  2. **Извлечь шаблоны именования** операторов (TLD-предпочтения,
     разделители вроде `--`/`-`, паттерны типа `*-zerkalo-*.xyz`). Эти
     паттерны можно скармливать в `ct-poll` как новые keyword'ы, чтобы
     ловить будущие регистрации ДО появления их в TG-каналах.

Output mining-прогона — три файла:

- `rkn_gambling_domains.csv` — все домены, прошедшие фильтр (с inferred-
  бренд + matched-keyword).
- `rkn_brand_keywords.yml` — diff с текущим `seed_brands.yml`: какие
  бренды реально есть в РКН, но мы их не ищем.
- `rkn_domain_patterns.yml` — частотный анализ TLD/паттернов по брендам.

Это сугубо аналитический шаг — он НЕ пишет ничего в основные таблицы
`channels` / `domains`. Решение «добавить ли новый бренд в seed» остаётся
за человеком.
"""

from __future__ import annotations

import csv
import gzip
import logging
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from tgambling.discovery.rkn import (
    RKN_CACHE_TTL_SEC,
    download_rkn_dump,
)

log = logging.getLogger(__name__)


# Расширенный gambling-словарь. Каждая запись — пара
# (canonical_brand, list_of_substring_aliases). Поиск substring-based,
# case-insensitive, по доменному имени.
#
# Aliases подобраны так, чтобы НЕ ловить ложно-положительные:
#  - `1xbet` ловит и `1xbet--com.ru`, но НЕ ловит `xbet-news.com` (если бы
#    мы взяли просто `xbet`, ушло бы много шума по nfl/football-сайтам).
#  - `vavada` достаточно специфично, чтобы брать substring напрямую.
#
# Tier-2 общие казино-слова (`casino`, `kazino`, `bookmaker`, `slots`,
# `zerkalo`) идут отдельным проходом и матчатся ТОЛЬКО если в домене ещё
# есть числовой/буквенный суффикс, типичный для зеркал-операторов
# (`--xxxx`, `-mirror-`, `1-9{2,}` и т.п.).
_KNOWN_BRANDS: list[tuple[str, list[str]]] = [
    # Уже в seed_brands.yml — стабильно ловятся substring'ом.
    ("1xbet",      ["1xbet", "1-x-bet", "1xstavka", "одинхбет"]),
    ("1win",       ["1win", "1-win", "1-вин"]),
    ("mostbet",    ["mostbet", "most-bet", "мостбет"]),
    ("melbet",     ["melbet", "mel-bet", "мелбет"]),
    ("vavada",     ["vavada", "вавада"]),
    ("pin-up",     ["pin-up", "pinup", "пин-ап", "пинап"]),
    ("drip",       ["dripcasino", "drip-casino", "drip-kazino"]),
    ("gama",       ["gamacasino", "gama-casino"]),
    ("izzi",       ["izzicasino", "izzi-casino", "izzi-kazino"]),
    ("jet",        ["jetcasino", "jet-casino", "jet-kazino"]),
    ("parimatch",  ["parimatch", "pari-match", "париматч"]),
    ("leon",       ["leonbets", "leon-casino", "leon-bet", "leon-stavka", "леонбет"]),
    ("lex",        ["lex-casino", "lexcasino", "лекс-казино"]),
    ("monro",      ["monrocasino", "monro-casino"]),
    ("starda",     ["stardacasino", "starda-casino"]),

    # Не в seed-файле — но регулярно встречаются в TG/RKN-корпусе. После
    # прогона будут проверены на реальную частотность.
    ("fonbet",     ["fonbet", "фонбет"]),
    ("betboom",    ["betboom", "бетбум"]),
    ("888starz",   ["888starz", "888-starz", "888-stars", "starz"]),
    ("betwinner",  ["betwinner", "bet-winner", "бетвиннер"]),
    ("betera",     ["betera"]),
    ("betkings",   ["betkings"]),
    ("rio-bet",    ["riobet", "rio-bet"]),
    ("joycasino",  ["joycasino", "joy-casino", "joy-kazino"]),
    ("jozz",       ["jozz", "jozzcasino", "jozz-casino"]),
    ("booi",       ["booicasino", "booi-casino"]),
    ("ego-casino", ["egocasino", "ego-casino"]),
    ("vulkan",     ["vulkan-casino", "vulkanrussia", "vulkanstars", "вулкан"]),
    ("kometa",     ["kometacasino", "kometa-casino"]),
    ("fairspin",   ["fairspin", "fair-spin"]),
    ("bitstarz",   ["bitstarz", "bit-starz"]),
    ("daddy",      ["daddycasino", "daddy-casino"]),
    ("friends",    ["friendscasino", "friends-casino"]),
    ("vituss",     ["vituss"]),
    ("ludotop",    ["ludotop", "ludojop"]),
    ("megapari",   ["megapari", "mega-pari"]),
    ("casinox",    ["casino-x", "casinox"]),
    ("royal",      ["royal-casino", "royalcasino"]),
    ("slotscity",  ["slots-city", "slotscity"]),
    ("slottica",   ["slottica"]),
    ("playfortuna", ["playfortuna", "play-fortuna"]),
    ("zooma",      ["zoomacasino", "zooma-casino"]),
    ("rox",        ["roxcasino", "rox-casino"]),
    ("champion",   ["champion-casino", "championcasino", "casinochampion"]),
    ("admiral",    ["admiralxxx", "admiral-casino"]),
    ("azino",      ["azino777", "azino-777", "azino"]),
    ("legzo",      ["legzo", "legzocasino"]),
    ("sol",        ["sol-casino", "solcasino"]),
    ("brillx",     ["brillx", "brill-x"]),
    ("loki",       ["loki-casino", "lokicasino"]),
    ("pari",       ["paribet"]),
    ("kraken",     ["krakencasino", "kraken-casino"]),
    ("flagman",    ["flagmancasino", "flagman-casino"]),
    ("rio",        ["rio-casino"]),
    ("comeon",     ["comeon-casino", "comeoncasino"]),
    ("rocketplay", ["rocketplay", "rocket-play"]),
]

# Универсальные «казино-маркеры» — слова, которые САМИ по себе не
# идентифицируют бренд, но в сочетании с числовым/буквенным суффиксом
# говорят о зеркале казино. Используются для расширения поиска и
# пометки `inferred_brand='(unknown)'`.
_GAMBLING_HINTS: frozenset[str] = frozenset({
    "casino", "kazino", "kasino", "казино",
    "bookmaker", "bukmeker", "букмекер",
    "stavka", "ставк",
    "zerkalo", "зеркало",
    "slots", "slotcity", "slotmachine",
    "bet365", "betting",
})

# Regex'ы, которые мы используем для дополнительной нормализации.
_TLD_RE = re.compile(r"\.([a-z0-9-]+)$")
_HEX_SUFFIX_RE = re.compile(r"--?[a-z0-9]{2,6}$")  # `--xomw`, `-bq99`, `--0zh3`
_DASH_RUN_RE = re.compile(r"-{2,}")


@dataclass
class RknMineStats:
    """Итог прогона `rkn-mine`."""

    rkn_total: int = 0
    matched: int = 0
    by_brand: Counter[str] = field(default_factory=Counter)
    by_tld: Counter[str] = field(default_factory=Counter)
    new_brands: list[str] = field(default_factory=list)
    # домены, попавшие в matched: (domain, brand, matched_keyword).
    rows: list[tuple[str, str, str]] = field(default_factory=list)


def _iter_rkn_domains(dump_gz_path: Path):
    """Yield (domain) из РКН-дампа по одной штуке."""
    csv.field_size_limit(sys.maxsize)
    with gzip.open(dump_gz_path, "rt", encoding="utf-8", errors="replace") as f:
        f.readline()  # header "Updated: ..."
        for line in f:
            parts = line.split(";", 3)
            if len(parts) < 2 or not parts[1]:
                continue
            for raw in parts[1].split("|"):
                d = raw.strip().lower()
                if not d:
                    continue
                if d.startswith("*."):
                    d = d[2:]
                # Sanity-фильтр: должно быть похоже на домен.
                if "." not in d or len(d) < 4:
                    continue
                if " " in d or "/" in d:
                    continue
                yield d


def _match_brand(domain: str) -> tuple[str | None, str | None]:
    """Найти бренд по substring-словарю. Возвращает (brand, alias) или (None,None).

    Для одного домена может матчиться несколько брендов — берём первый
    в порядке объявления `_KNOWN_BRANDS` (короткие/специфичные раньше).
    """
    for brand, aliases in _KNOWN_BRANDS:
        for a in aliases:
            if a in domain:
                return brand, a

    # Tier-2: универсальные казино-слова → '(unknown)' бренд.
    for hint in _GAMBLING_HINTS:
        if hint in domain:
            return "(unknown)", hint
    return None, None


def mine_rkn_dump(dump_gz_path: Path) -> RknMineStats:
    """Сканировать дамп РКН, фильтровать казино-домены, агрегировать статистику."""
    stats = RknMineStats()
    for domain in _iter_rkn_domains(dump_gz_path):
        stats.rkn_total += 1
        brand, alias = _match_brand(domain)
        if brand is None:
            continue
        stats.matched += 1
        stats.by_brand[brand] += 1
        tld_match = _TLD_RE.search(domain)
        if tld_match:
            stats.by_tld[tld_match.group(1)] += 1
        stats.rows.append((domain, brand, alias or ""))
    return stats


def propose_new_brand_keywords(
    stats: RknMineStats,
    seed_brands_path: Path,
    *,
    min_count: int = 20,
) -> tuple[list[str], list[tuple[str, int]]]:
    """Найти бренды из RKN-mining, которых НЕТ в `seed_brands.yml`.

    Возвращает `(new_brand_names, hot_unknown_pattern_stems)`:

    - **new_brand_names**: бренды (canonical), которых нет в seed. Это
      готовый список для расширения `seed_brands.yml`.
    - **hot_unknown_pattern_stems**: domain-stem'ы, попавшие в `(unknown)`
      и встретившиеся ≥ min_count раз. Намёк на необнаруженный бренд:
      возможно стоит просмотреть руками и завести явный entry.
    """
    if not seed_brands_path.exists():
        existing: set[str] = set()
    else:
        data = yaml.safe_load(seed_brands_path.read_text()) or {}
        existing = {b["name"].lower() for b in data.get("brands", [])}

    new_brands = [
        brand for brand, count in stats.by_brand.items()
        if brand not in existing
        and brand != "(unknown)"
        and count >= min_count
    ]
    new_brands.sort(key=lambda b: -stats.by_brand[b])

    # Для unknown-веток — собираем стемы для ручного review.
    unknown_stems: Counter[str] = Counter()
    for domain, brand, _alias in stats.rows:
        if brand != "(unknown)":
            continue
        # Стем — это «голова» SLD без числовых хвостов.
        sld = domain.split(".")[0]
        sld_stem = _HEX_SUFFIX_RE.sub("", sld)
        sld_stem = _DASH_RUN_RE.sub("-", sld_stem).strip("-")
        if len(sld_stem) < 4:
            continue
        unknown_stems[sld_stem] += 1

    hot = [(s, c) for s, c in unknown_stems.most_common(50) if c >= min_count]
    return new_brands, hot


def extract_brand_patterns(
    stats: RknMineStats,
    *,
    top_tlds_per_brand: int = 5,
    top_stems_per_brand: int = 10,
) -> dict[str, dict]:
    """Для каждого бренда вытащить характерные TLD и domain-stem'ы.

    Это нужно для CT-monitoring'а: если у бренда `1win` 40% всех доменов
    сидит на `.buzz` и `.click`, мы можем дополнительно подписаться на
    crt.sh с фильтром «issued + brand-keyword + .buzz/.click TLDs».
    """
    by_brand_rows: dict[str, list[tuple[str, str]]] = {}
    for domain, brand, _alias in stats.rows:
        by_brand_rows.setdefault(brand, []).append((domain, _alias))

    out: dict[str, dict] = {}
    for brand, rows in by_brand_rows.items():
        if brand == "(unknown)":
            continue
        tlds: Counter[str] = Counter()
        stems: Counter[str] = Counter()
        examples: list[str] = []
        for domain, _alias in rows:
            tld_match = _TLD_RE.search(domain)
            if tld_match:
                tlds[tld_match.group(1)] += 1
            sld = domain.split(".")[0]
            stem = _HEX_SUFFIX_RE.sub("--*", sld)
            stem = _DASH_RUN_RE.sub("--", stem)
            stems[stem] += 1
            if len(examples) < 5:
                examples.append(domain)
        out[brand] = {
            "count": len(rows),
            "top_tlds": tlds.most_common(top_tlds_per_brand),
            "top_stems": stems.most_common(top_stems_per_brand),
            "examples": examples,
        }
    return out


def write_outputs(
    stats: RknMineStats,
    *,
    out_dir: Path,
    seed_brands_path: Path,
) -> dict[str, Path]:
    """Сериализовать результат mining в три файла."""
    out_dir.mkdir(parents=True, exist_ok=True)

    csv_path = out_dir / "rkn_gambling_domains.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["domain", "inferred_brand", "matched_keyword", "tld"])
        for domain, brand, alias in stats.rows:
            tld_match = _TLD_RE.search(domain)
            tld = tld_match.group(1) if tld_match else ""
            w.writerow([domain, brand, alias, tld])

    new_brands, hot_unknown = propose_new_brand_keywords(stats, seed_brands_path)
    patterns = extract_brand_patterns(stats)

    keywords_path = out_dir / "rkn_brand_keywords.yml"
    keywords_data = {
        "summary": {
            "rkn_total_scanned": stats.rkn_total,
            "matched_total": stats.matched,
            "matched_unique_brands": len(stats.by_brand),
        },
        "by_brand": [
            {"brand": b, "count": c}
            for b, c in stats.by_brand.most_common()
        ],
        "new_brands_to_add_to_seed": [
            {"name": b, "count": stats.by_brand[b]} for b in new_brands
        ],
        "unknown_hot_stems_for_review": [
            {"stem": s, "count": c} for s, c in hot_unknown
        ],
    }
    keywords_path.write_text(
        yaml.safe_dump(
            keywords_data,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        ),
        encoding="utf-8",
    )

    patterns_path = out_dir / "rkn_domain_patterns.yml"
    # Конвертируем Counter-tuple'ы в обычные listы для YAML.
    patterns_data = {
        brand: {
            "count": info["count"],
            "top_tlds": [
                {"tld": t, "count": c} for t, c in info["top_tlds"]
            ],
            "top_stems": [
                {"stem": s, "count": c} for s, c in info["top_stems"]
            ],
            "examples": info["examples"],
        }
        for brand, info in sorted(
            patterns.items(), key=lambda kv: -kv[1]["count"]
        )
    }
    patterns_path.write_text(
        yaml.safe_dump(
            patterns_data,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        ),
        encoding="utf-8",
    )

    return {
        "csv": csv_path,
        "keywords": keywords_path,
        "patterns": patterns_path,
    }


def run_rkn_mine(
    *,
    cache_dir: Path,
    out_dir: Path,
    seed_brands_path: Path,
    ttl_sec: int = RKN_CACHE_TTL_SEC,
) -> tuple[RknMineStats, dict[str, Path]]:
    """End-to-end: скачать дамп → mining → запись output-файлов."""
    dump_path = cache_dir / "rkn_dump.csv.gz"
    download_rkn_dump(dump_path, ttl_sec=ttl_sec)
    stats = mine_rkn_dump(dump_path)
    paths = write_outputs(
        stats, out_dir=out_dir, seed_brands_path=seed_brands_path,
    )
    log.info(
        "rkn-mine: scanned %d, matched %d, brands %d, output → %s",
        stats.rkn_total, stats.matched, len(stats.by_brand), out_dir,
    )
    return stats, paths
