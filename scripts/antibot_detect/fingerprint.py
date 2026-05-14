"""Извлечь стабильные «отпечатки» (fingerprints) домена из ProbeResult + NetworkProbeResult.

Эти отпечатки используются `cluster.py` для группировки доменов в операторские
кластеры.

Сильные (используются для merge):
- `tls_spki_sha256` — SHA256 SubjectPublicKeyInfo TLS-сертификата.
- `tls_san` — DNS-SAN list (если у двух доменов >=2 общих SAN или 1 общий SAN,
  отличный от их собственных hostnames).
- `favicon_sha256`.
- `html_head_sha256` — sha256 от нормализованного `<head>`-фрагмента.
- `px_node_id` — нода PerimeterX, извлечённая из `via: PS-…` или `x-px`.
- `cf_ray_dc` — datacenter-tag Cloudflare из `cf-ray: <id>-<DC>`.

Слабые (хранятся для отчёта, в кластеринг прямо не используются):
- `ip_v4`, `asns`, `tls_issuer_cn`.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from detector import DetectionResult
from network import NetworkProbeResult

# `via: 1.1 PS-LAX-04uTv37:3 (W)` или `x-px: ht PS-LAX-04uTv37LAX`
PX_NODE_RE = re.compile(r"\bPS-([A-Z]{2,4})-([A-Za-z0-9]+)", re.I)
CF_RAY_DC_RE = re.compile(r"^[0-9a-f]+-([A-Z]{3})$", re.I)

# Нормализация <head>: убираем nonce, csrf, timestamps, build-hashes.
HEAD_OPEN = re.compile(r"<head\b[^>]*>", re.I)
HEAD_CLOSE = re.compile(r"</head>", re.I)
NONCE_RE = re.compile(
    r"""(nonce|csrf|csrf-token|csrfToken|build|hash|v|version|t|timestamp)="[^"]{4,128}\"""",
    re.I,
)
DIGITS_LONG_RE = re.compile(r"\d{10,}")  # epoch-таймстампы, build-numbers


@dataclass
class Fingerprint:
    """Снимок «кто этот домен» по техническим сигналам."""

    domain: str
    ip_v4: list[str] = field(default_factory=list)
    ip_v6: list[str] = field(default_factory=list)
    asns: list[str] = field(default_factory=list)
    tls_spki_sha256: str | None = None
    tls_issuer_cn: str | None = None
    tls_san: set[str] = field(default_factory=set)
    favicon_sha256: str | None = None
    html_head_sha256: str | None = None
    px_node_id: str | None = None
    cf_ray_dc: str | None = None
    title: str | None = None
    bot_mgmt_verdicts: dict[str, int] = field(default_factory=dict)
    final_status: int | None = None


TITLE_RE = re.compile(r"<title[^>]*>([^<]{0,200})</title>", re.I | re.S)


def _normalize_head(body: str) -> str | None:
    """Извлечь <head>...</head>, убрать переменные атрибуты, вернуть нормализованный текст."""
    m_open = HEAD_OPEN.search(body)
    if not m_open:
        return None
    m_close = HEAD_CLOSE.search(body, m_open.end())
    if not m_close:
        return None
    head = body[m_open.end() : m_close.start()].strip()
    head = NONCE_RE.sub("", head)
    head = DIGITS_LONG_RE.sub("N", head)
    head = re.sub(r"\s+", " ", head)
    return head.lower()


def _extract_px_node(headers: dict[str, str]) -> str | None:
    """`PS-LAX-04uTv37` из via/x-px (по сути ID серверной ноды PerimeterX)."""
    for hname in ("via", "x-px"):
        v = headers.get(hname.lower())
        if v:
            m = PX_NODE_RE.search(v)
            if m:
                return f"PS-{m.group(1).upper()}-{m.group(2)}"
    return None


def _extract_cf_ray_dc(headers: dict[str, str]) -> str | None:
    """`cf-ray: 8b1ee2a8...c5-FRA` -> 'FRA'."""
    v = headers.get("cf-ray")
    if not v:
        return None
    m = CF_RAY_DC_RE.match(v.strip())
    return m.group(1).upper() if m else None


def build_fingerprint(
    *,
    domain: str,
    detection: DetectionResult | None,
    network: NetworkProbeResult | None,
    body_text: str | None = None,
    response_headers: dict[str, str] | None = None,
) -> Fingerprint:
    """Собрать Fingerprint из всего, что у нас есть."""
    fp = Fingerprint(domain=domain.lower().strip("/"))

    if network is not None:
        fp.ip_v4 = list(network.a_records)
        fp.ip_v6 = list(network.aaaa_records)
        fp.asns = sorted(set(network.asn_by_ip.values()))
        fp.tls_spki_sha256 = network.tls_spki_sha256
        fp.tls_issuer_cn = network.tls_issuer_cn
        fp.tls_san = {s.lower().lstrip("*.") for s in network.tls_san_dns}
        fp.favicon_sha256 = network.favicon_sha256

    hdrs = response_headers or {}
    if detection is not None and detection.raw_fast and not hdrs:
        # raw_fast хранит только имена; реальный headers-map есть только если
        # вызвали с probe_result; пока пользуемся только тем, что есть.
        hdrs = {}

    if hdrs:
        fp.px_node_id = _extract_px_node(hdrs)
        fp.cf_ray_dc = _extract_cf_ray_dc(hdrs)

    if body_text:
        head = _normalize_head(body_text)
        if head:
            fp.html_head_sha256 = hashlib.sha256(head.encode("utf-8")).hexdigest()
        title_m = TITLE_RE.search(body_text)
        if title_m:
            fp.title = title_m.group(1).strip()[:200]

    if detection is not None:
        fp.bot_mgmt_verdicts = {v.vendor: v.score for v in detection.verdicts}
        fp.final_status = detection.fast_status

    return fp
