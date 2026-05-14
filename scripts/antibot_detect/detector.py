"""Оркестратор детектора.

Запускает `http_probe`, прикладывает каталог `signatures` к собранным
сигналам и (по флагу или при low confidence) добивает `browser_probe`.

Возвращает `DetectionResult` — список `Verdict` по убыванию score.

Дизайн: ни один из стеков нельзя различить со 100% уверенностью на одних
HTTP-сигналах (PX/DataDome/Kasada иногда прячутся за CDN-edge). Поэтому
выдаём ranked-list, а не единичный verdict.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field

from http_probe import http_probe
from signatures import SIGNATURES, Signature

try:
    from browser_probe import browser_probe
except ImportError:  # pragma: no cover — playwright опционален для tests
    browser_probe = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


@dataclass
class Evidence:
    signature: str  # human description
    signal_type: str  # cookie | header | script | body | network
    matched_value: str


@dataclass
class Verdict:
    vendor: str
    category: str
    score: int  # 0-100, сумма confidences (capped at 100)
    evidence: list[Evidence] = field(default_factory=list)


@dataclass
class DetectionResult:
    url: str
    final_url: str
    fast_status: int | None
    deep_used: bool
    verdicts: list[Verdict] = field(default_factory=list)
    raw_fast: dict | None = None
    raw_deep: dict | None = None
    error: str | None = None

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "final_url": self.final_url,
            "fast_status": self.fast_status,
            "deep_used": self.deep_used,
            "error": self.error,
            "verdicts": [
                {
                    "vendor": v.vendor,
                    "category": v.category,
                    "score": v.score,
                    "evidence": [asdict(e) for e in v.evidence],
                }
                for v in self.verdicts
            ],
            "raw_fast": self.raw_fast,
            "raw_deep": self.raw_deep,
        }


def _match_signatures(
    *,
    cookies: dict[str, str],
    headers: dict[str, str],
    script_srcs: list[str],
    network_urls: list[str],
    body_text: str,
    signatures: list[Signature] = SIGNATURES,
) -> dict[str, Verdict]:
    """Прогнать все сигнатуры по собранным сигналам, собрать Verdict по vendor."""
    by_vendor: dict[str, Verdict] = {}
    # Нормализуем headers в lower-case один раз.
    hdrs_lc = {k.lower(): v for k, v in headers.items()}

    for sig in signatures:
        matched_value: str | None = None
        signal_type: str | None = None

        if sig.cookie_re is not None:
            for name in cookies:
                if sig.cookie_re.search(name):
                    matched_value = name
                    signal_type = "cookie"
                    break

        if matched_value is None and sig.header_name is not None:
            value = hdrs_lc.get(sig.header_name.lower())
            if value is not None and (
                sig.header_value_re is None or sig.header_value_re.search(value)
            ):
                matched_value = f"{sig.header_name}: {value[:120]}"
                signal_type = "header"

        if matched_value is None and sig.script_url_substring:
            for src in script_srcs:
                if sig.script_url_substring in src:
                    matched_value = src[:200]
                    signal_type = "script"
                    break

        if matched_value is None and sig.network_url_substring:
            for u in network_urls:
                if sig.network_url_substring in u:
                    matched_value = u[:200]
                    signal_type = "network"
                    break

        if matched_value is None and sig.body_text_re is not None:
            m = sig.body_text_re.search(body_text)
            if m:
                matched_value = m.group(0)[:120]
                signal_type = "body"

        if matched_value is None or signal_type is None:
            continue

        ev = Evidence(
            signature=sig.description, signal_type=signal_type, matched_value=matched_value
        )
        v = by_vendor.get(sig.vendor)
        if v is None:
            v = Verdict(vendor=sig.vendor, category=sig.category, score=0, evidence=[])
            by_vendor[sig.vendor] = v
        v.score = min(100, v.score + sig.confidence)
        v.evidence.append(ev)
    return by_vendor


def detect(
    url: str,
    *,
    deep: bool = False,
    no_deep: bool = False,
    deep_threshold: int = 60,
    proxy: str | None = None,
    user_agent: str | None = None,
    headless: bool = True,
) -> DetectionResult:
    """Определить antibot/captcha-стек по URL.

    - `deep=True` — всегда запускать browser_probe.
    - `no_deep=True` — никогда не запускать browser_probe.
    - Иначе deep запускается, если score лучшего verdict-а < `deep_threshold`.
    """
    fast_kwargs: dict = {}
    if user_agent:
        fast_kwargs["user_agent"] = user_agent
    if proxy:
        fast_kwargs["proxy"] = proxy

    fast = http_probe(url, **fast_kwargs)
    by_vendor = _match_signatures(
        cookies=fast.cookies,
        headers=fast.headers,
        script_srcs=fast.script_srcs,
        network_urls=[],
        body_text=fast.body_excerpt,
    )
    best_score = max((v.score for v in by_vendor.values()), default=0)

    deep_used = False
    deep_raw: dict | None = None
    run_deep = (not no_deep) and (deep or (best_score < deep_threshold))
    if run_deep and browser_probe is not None:
        try:
            deep_kw: dict = {"headless": headless}
            if user_agent:
                deep_kw["user_agent"] = user_agent
            if proxy:
                deep_kw["proxy"] = proxy
            deep_res = browser_probe(url, **deep_kw)
            deep_used = True
            deep_raw = {
                "final_url": deep_res.final_url,
                "status": deep_res.status,
                "cookie_names": sorted(deep_res.cookies.keys()),
                "header_names": sorted(deep_res.headers.keys()),
                "network_url_count": len(deep_res.network_urls),
                "error": deep_res.error,
            }
            merged_cookies = {**fast.cookies, **deep_res.cookies}
            merged_headers = {**fast.headers, **deep_res.headers}
            by_vendor = _match_signatures(
                cookies=merged_cookies,
                headers=merged_headers,
                script_srcs=fast.script_srcs,
                network_urls=deep_res.network_urls,
                body_text=fast.body_excerpt + "\n" + deep_res.dom_excerpt,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("deep probe failed: %s", e)
            deep_raw = {"error": f"{type(e).__name__}: {e}"}

    verdicts = sorted(by_vendor.values(), key=lambda v: -v.score)
    raw_fast = {
        "status": fast.status,
        "final_url": fast.final_url,
        "elapsed_ms": fast.elapsed_ms,
        "error": fast.error,
        "cookie_names": sorted(fast.cookies.keys()),
        "header_names": sorted(fast.headers.keys()),
        "script_src_count": len(fast.script_srcs),
        "body_size": fast.body_size,
    }
    return DetectionResult(
        url=url,
        final_url=fast.final_url,
        fast_status=fast.status,
        deep_used=deep_used,
        verdicts=verdicts,
        raw_fast=raw_fast,
        raw_deep=deep_raw,
        error=fast.error,
    )
