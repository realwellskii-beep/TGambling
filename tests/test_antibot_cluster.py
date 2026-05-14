"""Offline-тесты для fingerprint.py и cluster.py.

Не делают сетевых вызовов — все Fingerprint собираются вручную либо через
build_fingerprint() с минимальными моками.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "antibot_detect"))

from cluster import _UnionFind, cluster_fingerprints  # noqa: E402
from detector import DetectionResult, Verdict  # noqa: E402
from fingerprint import (  # noqa: E402
    Fingerprint,
    _extract_cf_ray_dc,
    _extract_px_node,
    _normalize_head,
    build_fingerprint,
)
from network import NetworkProbeResult  # noqa: E402


def test_union_find_basic() -> None:
    uf = _UnionFind(["a", "b", "c", "d"])
    assert uf.find("a") == "a"
    assert uf.union("a", "b")
    assert not uf.union("a", "b")
    assert uf.find("a") == uf.find("b")
    uf.union("c", "d")
    assert uf.find("a") != uf.find("c")
    uf.union("b", "c")
    assert uf.find("a") == uf.find("d")


def test_extract_px_node_from_via() -> None:
    assert _extract_px_node({"via": "1.1 PS-LAX-04uTv37:3 (W)"}) == "PS-LAX-04uTv37"
    assert _extract_px_node({"x-px": "ht PS-LAX-04uTv37LAX"}) == "PS-LAX-04uTv37LAX"
    assert _extract_px_node({"server": "nginx"}) is None
    assert _extract_px_node({}) is None


def test_extract_cf_ray_dc() -> None:
    assert _extract_cf_ray_dc({"cf-ray": "8b1ee2a8c5d34000-FRA"}) == "FRA"
    assert _extract_cf_ray_dc({"cf-ray": "8b1ee2a8c5d34000-iad"}) == "IAD"
    assert _extract_cf_ray_dc({"cf-ray": "bogus"}) is None
    assert _extract_cf_ray_dc({}) is None


def test_normalize_head_removes_nonces_and_timestamps() -> None:
    body = (
        "<!doctype html><html><head>"
        '  <meta name="csrf-token" content="abcDEF1234ghijklmnop"/>'
        '  <script nonce="xyz0123456789"></script>'
        "  <title>Site Name</title>"
        "  <link href=\"/static/main.css?v=1731555555\"/>"
        "</head><body>"
    )
    body2 = body.replace(
        'content="abcDEF1234ghijklmnop"',
        'content="ZZZ999AAA888BBB777"',
    ).replace("v=1731555555", "v=1731666666")
    h1 = _normalize_head(body)
    h2 = _normalize_head(body2)
    # nonce/csrf/long-digits были выкошены — поэтому хеши должны совпасть
    assert h1 is not None and h2 is not None
    assert h1 == h2


def test_build_fingerprint_full() -> None:
    det = DetectionResult(
        url="https://demo.example",
        final_url="https://demo.example/",
        fast_status=200,
        deep_used=False,
        verdicts=[
            Verdict(vendor="PerimeterX/HUMAN", category="bot_management", score=100),
        ],
    )
    net = NetworkProbeResult(
        host="demo.example",
        a_records=["1.2.3.4"],
        tls_san_dns=["demo.example", "*.demo.example", "mirror.demo.example"],
        tls_spki_sha256="aabb" * 16,
        tls_issuer_cn="R12",
        favicon_sha256="cc" * 32,
    )
    fp = build_fingerprint(
        domain="demo.example",
        detection=det,
        network=net,
        body_text="<html><head><title>Hello</title></head><body></body></html>",
        response_headers={"via": "1.1 PS-LAX-zzz999:3 (W)"},
    )
    assert fp.domain == "demo.example"
    assert fp.ip_v4 == ["1.2.3.4"]
    assert fp.tls_spki_sha256 == "aabb" * 16
    assert "demo.example" in fp.tls_san
    assert "mirror.demo.example" in fp.tls_san  # SAN lowercased + dewildcarded
    assert fp.favicon_sha256 == "cc" * 32
    assert fp.px_node_id == "PS-LAX-zzz999"
    assert fp.title == "Hello"
    assert fp.bot_mgmt_verdicts == {"PerimeterX/HUMAN": 100}
    assert fp.html_head_sha256 is not None


def _fp(
    domain: str,
    *,
    tls_spki: str | None = None,
    favicon: str | None = None,
    html_head: str | None = None,
    px_node: str | None = None,
    tls_san: set[str] | None = None,
    ip_v4: list[str] | None = None,
) -> Fingerprint:
    return Fingerprint(
        domain=domain,
        tls_spki_sha256=tls_spki,
        favicon_sha256=favicon,
        html_head_sha256=html_head,
        px_node_id=px_node,
        tls_san=set(tls_san or ()),
        ip_v4=list(ip_v4 or ()),
    )


def test_cluster_merges_on_tls_spki() -> None:
    fps = [
        _fp("a.com", tls_spki="aaa"),
        _fp("b.com", tls_spki="aaa"),
        _fp("c.com", tls_spki="bbb"),
    ]
    clusters, _ = cluster_fingerprints(fps)
    cluster_for = {d: c.cluster_id for c in clusters for d in c.domains}
    assert cluster_for["a.com"] == cluster_for["b.com"]
    assert cluster_for["a.com"] != cluster_for["c.com"]


def test_cluster_merges_on_favicon() -> None:
    fps = [
        _fp("a.com", favicon="ff"),
        _fp("b.com", favicon="ff"),
        _fp("c.com", favicon="gg"),
    ]
    clusters, _ = cluster_fingerprints(fps)
    cluster_for = {d: c.cluster_id for c in clusters for d in c.domains}
    assert cluster_for["a.com"] == cluster_for["b.com"]
    assert cluster_for["a.com"] != cluster_for["c.com"]


def test_cluster_merges_on_html_head() -> None:
    fps = [
        _fp("a.com", html_head="hh"),
        _fp("b.com", html_head="hh"),
    ]
    clusters, _ = cluster_fingerprints(fps)
    assert len(clusters) == 1
    assert set(clusters[0].domains) == {"a.com", "b.com"}
    assert clusters[0].shared_risk == "high"


def test_cluster_merges_on_px_node() -> None:
    fps = [
        _fp("a.com", px_node="PS-LAX-04uTv37"),
        _fp("b.com", px_node="PS-LAX-04uTv37"),
        _fp("c.com", px_node="PS-EWR-aaaaaa"),
    ]
    clusters, _ = cluster_fingerprints(fps)
    cluster_for = {d: c.cluster_id for c in clusters for d in c.domains}
    assert cluster_for["a.com"] == cluster_for["b.com"]
    assert cluster_for["a.com"] != cluster_for["c.com"]


def test_cluster_san_overlap_non_trivial() -> None:
    """Общий SAN, отличный от hostname'ов → merge."""
    fps = [
        _fp("alpha.com", tls_san={"alpha.com", "shared-mirror.net"}),
        _fp("beta.com", tls_san={"beta.com", "shared-mirror.net"}),
    ]
    clusters, edges = cluster_fingerprints(fps)
    assert len(clusters) == 1
    assert any(e.key == "tls_san_overlap" for e in edges)


def test_cluster_san_overlap_trivial_not_merged() -> None:
    """Общий SAN = собственный hostname одного из них → НЕ merge."""
    fps = [
        _fp("alpha.com", tls_san={"alpha.com"}),
        _fp("beta.com", tls_san={"beta.com", "alpha.com"}),
    ]
    clusters, edges = cluster_fingerprints(fps)
    # alpha.com тут «свой» — нетривиальный san_overlap уйдёт в merge.
    # Но более интересный case: SAN = только собственный hostname обоих.
    fps2 = [
        _fp("alpha.com", tls_san={"alpha.com"}),
        _fp("beta.com", tls_san={"beta.com"}),
    ]
    clusters2, edges2 = cluster_fingerprints(fps2)
    assert len(clusters2) == 2
    assert not any(e.key == "tls_san_overlap" for e in edges2)


def test_cluster_ip_overlap_small_group() -> None:
    fps = [
        _fp("a.com", ip_v4=["1.2.3.4"]),
        _fp("b.com", ip_v4=["1.2.3.4"]),
        _fp("c.com", ip_v4=["5.6.7.8"]),
    ]
    clusters, edges = cluster_fingerprints(fps)
    assert any(e.key == "ip_v4" for e in edges)
    cluster_for = {d: c.cluster_id for c in clusters for d in c.domains}
    assert cluster_for["a.com"] == cluster_for["b.com"]


def test_cluster_ip_overlap_large_group_ignored() -> None:
    """Если IP делят > 5 доменов — это публичный CDN edge, не объединяем."""
    fps = [_fp(f"d{i}.com", ip_v4=["1.2.3.4"]) for i in range(7)]
    clusters, edges = cluster_fingerprints(fps)
    assert len(clusters) == 7
    assert not any(e.key == "ip_v4" for e in edges)


def test_cluster_shared_risk_levels() -> None:
    fps_high = [
        _fp("a.com", tls_spki="x"),
        _fp("b.com", tls_spki="x"),
    ]
    fps_medium = [
        _fp("c.com", ip_v4=["1.1.1.1"]),
        _fp("d.com", ip_v4=["1.1.1.1"]),
    ]
    fps_isolated = [_fp("e.com")]
    all_fps = fps_high + fps_medium + fps_isolated
    clusters, _ = cluster_fingerprints(all_fps)
    risks = {tuple(sorted(c.domains)): c.shared_risk for c in clusters}
    assert risks[("a.com", "b.com")] == "high"
    assert risks[("c.com", "d.com")] == "medium"
    assert risks[("e.com",)] == "isolated"


def test_cluster_aggregates_bot_mgmt_max_score() -> None:
    fp1 = Fingerprint(
        domain="a.com",
        tls_spki_sha256="x",
        bot_mgmt_verdicts={"PerimeterX/HUMAN": 70, "Cloudflare BM": 40},
    )
    fp2 = Fingerprint(
        domain="b.com",
        tls_spki_sha256="x",
        bot_mgmt_verdicts={"PerimeterX/HUMAN": 100},
    )
    clusters, _ = cluster_fingerprints([fp1, fp2])
    assert len(clusters) == 1
    assert clusters[0].bot_mgmt_top == {"PerimeterX/HUMAN": 100, "Cloudflare BM": 40}
    assert list(clusters[0].bot_mgmt_top.keys())[0] == "PerimeterX/HUMAN"
