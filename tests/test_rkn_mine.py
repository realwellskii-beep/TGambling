"""Тесты RKN-corpus mining."""

from __future__ import annotations

import gzip
from pathlib import Path

import yaml

from tgambling.discovery.rkn_mine import (
    extract_brand_patterns,
    mine_rkn_dump,
    propose_new_brand_keywords,
    write_outputs,
)


def _make_synthetic_dump(path: Path, domains: list[str]) -> None:
    """Создаёт mini-dump в формате RKN: первая строка — header, потом
    строки `IP;DOMAIN;URL;...`."""
    lines = ["Updated: 2026-01-01 00:00:00\n"]
    for d in domains:
        # Реальный формат: IP-LIST;DOMAIN-LIST;URL;ORG;...
        lines.append(f"1.2.3.4;{d};;;;;\n")
    with gzip.open(path, "wt", encoding="utf-8") as f:
        f.writelines(lines)


def test_mine_extracts_known_brands(tmp_path: Path) -> None:
    """Mining должен отнести 1win/vavada/pin-up к правильным брендам."""
    dump = tmp_path / "mini.csv.gz"
    _make_synthetic_dump(dump, [
        "1win-bukmeker--xomw.buzz",
        "vavada--zerkalo.xyz",
        "pin-up-casino.ru",
        "innocent-site.com",  # без казино-keyword'ов
        "joycasino-online.net",
        "azino777-mirror.click",
    ])
    stats = mine_rkn_dump(dump)
    assert stats.rkn_total == 6
    # 5 из 6 должны попасть в матч (innocent-site не имеет ни одного hint'а).
    assert stats.matched == 5
    assert stats.by_brand["1win"] == 1
    assert stats.by_brand["vavada"] == 1
    assert stats.by_brand["pin-up"] == 1
    assert stats.by_brand["joycasino"] == 1
    assert stats.by_brand["azino"] == 1


def test_mine_handles_wildcard_and_unknown(tmp_path: Path) -> None:
    """Wildcard'ы → strip, generic-keyword'ы → '(unknown)'."""
    dump = tmp_path / "mini.csv.gz"
    _make_synthetic_dump(dump, [
        "*.vavada-mirror.com",          # wildcard → vavada-mirror.com
        "freshcasino-best.online",      # casino-hint, не в нашем словаре → unknown
        "*.kazino-vulkanstars.xyz",     # wildcard → vulkan (vulkanstars alias)
    ])
    stats = mine_rkn_dump(dump)
    assert stats.matched == 3
    assert stats.by_brand["vavada"] >= 1
    assert stats.by_brand["(unknown)"] >= 1
    assert stats.by_brand["vulkan"] >= 1


def test_propose_new_brands_filters_existing_seed(tmp_path: Path) -> None:
    """Бренды из seed_brands.yml исключаются из «новых»."""
    dump = tmp_path / "mini.csv.gz"
    domains = (
        # 25 vavada-доменов — vavada уже в seed.
        [f"vavada-{i:03d}.xyz" for i in range(25)]
        # 25 joycasino-доменов — joycasino НЕ в seed.
        + [f"joycasino-{i:03d}.xyz" for i in range(25)]
    )
    _make_synthetic_dump(dump, domains)
    stats = mine_rkn_dump(dump)
    seed_path = tmp_path / "seed.yml"
    seed_path.write_text(yaml.safe_dump({
        "brands": [
            {"name": "vavada", "queries": ["vavada"]},
            {"name": "1win", "queries": ["1win"]},
        ]
    }))
    new_brands, _hot = propose_new_brand_keywords(
        stats, seed_path, min_count=10,
    )
    assert "joycasino" in new_brands
    assert "vavada" not in new_brands  # уже в seed


def test_propose_new_brands_respects_min_count(tmp_path: Path) -> None:
    """Бренды с малой частотой не попадают в proposed."""
    dump = tmp_path / "mini.csv.gz"
    _make_synthetic_dump(dump, [
        "joycasino-1.xyz",
        "joycasino-2.xyz",  # всего 2 joycasino — ниже min_count=10
        "1win-mirror.com",
    ])
    stats = mine_rkn_dump(dump)
    seed_path = tmp_path / "seed.yml"
    seed_path.write_text(yaml.safe_dump({"brands": [
        {"name": "1win", "queries": ["1win"]},
    ]}))
    new_brands, _hot = propose_new_brand_keywords(
        stats, seed_path, min_count=10,
    )
    assert "joycasino" not in new_brands  # есть, но <10
    new_brands_loose, _ = propose_new_brand_keywords(
        stats, seed_path, min_count=1,
    )
    assert "joycasino" in new_brands_loose


def test_extract_patterns_groups_by_brand_tld(tmp_path: Path) -> None:
    """Pattern-mining находит TOP TLD по бренду."""
    dump = tmp_path / "mini.csv.gz"
    domains = (
        [f"1win-bukmeker-{i}.buzz" for i in range(10)]
        + [f"1win-mirror-{i}.click" for i in range(5)]
        + [f"1win-online-{i}.xyz" for i in range(2)]
    )
    _make_synthetic_dump(dump, domains)
    stats = mine_rkn_dump(dump)
    patterns = extract_brand_patterns(stats)
    assert "1win" in patterns
    tld_dict = dict(patterns["1win"]["top_tlds"])
    assert tld_dict.get("buzz") == 10
    assert tld_dict.get("click") == 5
    assert tld_dict.get("xyz") == 2
    assert patterns["1win"]["count"] == 17


def test_write_outputs_creates_three_files(tmp_path: Path) -> None:
    """`write_outputs` создаёт CSV + 2 YAML."""
    dump = tmp_path / "mini.csv.gz"
    _make_synthetic_dump(dump, [
        "1win-zerkalo.xyz", "vavada--a.com", "joycasino.net",
    ])
    stats = mine_rkn_dump(dump)
    seed_path = tmp_path / "seed.yml"
    seed_path.write_text(yaml.safe_dump({"brands": []}))
    paths = write_outputs(stats, out_dir=tmp_path / "out", seed_brands_path=seed_path)

    assert paths["csv"].exists()
    assert paths["keywords"].exists()
    assert paths["patterns"].exists()
    # CSV-парсинг — должно быть 3 строки + header.
    csv_text = paths["csv"].read_text()
    assert csv_text.count("\n") == 4  # header + 3 rows
    # YAML-keywords — корректный YAML, содержит summary.
    kw = yaml.safe_load(paths["keywords"].read_text())
    assert kw["summary"]["rkn_total_scanned"] == 3
    assert kw["summary"]["matched_total"] == 3
    # YAML-patterns — корректный YAML, бренды есть.
    pat = yaml.safe_load(paths["patterns"].read_text())
    assert "1win" in pat
    assert pat["1win"]["count"] == 1


def test_mine_skips_invalid_lines(tmp_path: Path) -> None:
    """Битые строки / пустые домены не должны ронять mining."""
    dump = tmp_path / "mini.csv.gz"
    with gzip.open(dump, "wt", encoding="utf-8") as f:
        f.write("Updated: 2026-01-01\n")
        f.write(";\n")  # пустой домен
        f.write("1.2.3.4;\n")  # пустой домен
        f.write("1.2.3.4;ok-vavada.xyz;url;org;\n")
        f.write("1.2.3.4;some space domain.com;;\n")  # пробел — невалидный домен
        f.write("1.2.3.4;a;\n")  # слишком короткий
    stats = mine_rkn_dump(dump)
    # Только один валидный домен.
    assert stats.matched == 1
    assert stats.by_brand["vavada"] == 1
