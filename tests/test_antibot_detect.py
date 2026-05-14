"""Pure-offline tests для antibot_detect. Никаких сетевых запросов."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_DIR = ROOT / "scripts" / "antibot_detect"
sys.path.insert(0, str(MODULE_DIR))

from detector import _match_signatures  # noqa: E402
from http_probe import SCRIPT_SRC_RE  # noqa: E402
from signatures import SIGNATURES  # noqa: E402


def test_signatures_well_formed() -> None:
    """Каждая сигнатура должна иметь vendor/category/description и хоть одно signal-поле."""
    for sig in SIGNATURES:
        assert sig.vendor
        assert sig.category in {"bot_management", "captcha", "waf"}
        assert sig.description
        assert sig.confidence > 0
        has_signal = any(
            [
                sig.cookie_re is not None,
                sig.header_name is not None,
                sig.script_url_substring is not None,
                sig.network_url_substring is not None,
                sig.body_text_re is not None,
            ]
        )
        assert has_signal, f"Signature {sig.vendor!r}/{sig.description!r} has no signal-field"


def test_perimeterx_via_cookie() -> None:
    by_vendor = _match_signatures(
        cookies={"_pxhd": "abc", "_pxvid": "xyz", "session": "s"},
        headers={},
        script_srcs=[],
        network_urls=[],
        body_text="",
    )
    assert "PerimeterX/HUMAN" in by_vendor
    v = by_vendor["PerimeterX/HUMAN"]
    assert v.score >= 90
    cookie_evs = [e for e in v.evidence if e.signal_type == "cookie"]
    assert cookie_evs


def test_datadome_via_header_only() -> None:
    by_vendor = _match_signatures(
        cookies={},
        headers={"x-datadome": "blocked"},
        script_srcs=[],
        network_urls=[],
        body_text="",
    )
    assert "DataDome" in by_vendor
    assert by_vendor["DataDome"].score >= 80


def test_cloudflare_bm_via_cookie_and_server() -> None:
    by_vendor = _match_signatures(
        cookies={"__cf_bm": "abc"},
        headers={"server": "cloudflare"},
        script_srcs=[],
        network_urls=[],
        body_text="",
    )
    assert "Cloudflare BM" in by_vendor
    v = by_vendor["Cloudflare BM"]
    assert v.score >= 85
    sig_types = {e.signal_type for e in v.evidence}
    assert "cookie" in sig_types
    assert "header" in sig_types


def test_akamai_via_abck() -> None:
    by_vendor = _match_signatures(
        cookies={"_abck": "x", "bm_sz": "y"},
        headers={},
        script_srcs=[],
        network_urls=[],
        body_text="",
    )
    assert "Akamai BM" in by_vendor
    assert by_vendor["Akamai BM"].score >= 90


def test_imperva_via_incap_cookie() -> None:
    by_vendor = _match_signatures(
        cookies={"visid_incap_12345": "abc", "incap_ses_67_89": "xyz"},
        headers={},
        script_srcs=[],
        network_urls=[],
        body_text="",
    )
    assert "Imperva" in by_vendor


def test_kasada_via_header() -> None:
    by_vendor = _match_signatures(
        cookies={},
        headers={"x-kpsdk-ct": "abc", "x-kpsdk-cd": "def"},
        script_srcs=[],
        network_urls=[],
        body_text="",
    )
    assert "Kasada" in by_vendor


def test_aws_waf_via_cookie() -> None:
    by_vendor = _match_signatures(
        cookies={"aws-waf-token": "abc"},
        headers={},
        script_srcs=[],
        network_urls=[],
        body_text="",
    )
    assert "AWS WAF" in by_vendor


def test_geetest_script_and_inline() -> None:
    by_vendor = _match_signatures(
        cookies={},
        headers={},
        script_srcs=["https://static.geetest.com/v4/gt4.js"],
        network_urls=[],
        body_text='<div class="gc-wrapper">drag</div>',
    )
    geetest = [v for v in by_vendor.values() if "Geetest" in v.vendor]
    assert geetest


def test_hcaptcha_script() -> None:
    by_vendor = _match_signatures(
        cookies={},
        headers={},
        script_srcs=["https://js.hcaptcha.com/1/api.js"],
        network_urls=[],
        body_text="",
    )
    assert "hCaptcha" in by_vendor


def test_recaptcha_script() -> None:
    by_vendor = _match_signatures(
        cookies={},
        headers={},
        script_srcs=["https://www.google.com/recaptcha/api.js"],
        network_urls=[],
        body_text="",
    )
    assert "reCAPTCHA" in by_vendor


def test_arkose_script() -> None:
    by_vendor = _match_signatures(
        cookies={},
        headers={},
        script_srcs=["https://client-api.arkoselabs.com/v2/abc/api.js"],
        network_urls=[],
        body_text="",
    )
    assert "Arkose Labs (FunCaptcha)" in by_vendor


def test_no_known_signals() -> None:
    by_vendor = _match_signatures(
        cookies={"sessionid": "x", "csrftoken": "y"},
        headers={"server": "nginx"},
        script_srcs=["https://example.com/app.js"],
        network_urls=[],
        body_text="<html><body>hello world</body></html>",
    )
    assert by_vendor == {}


def test_perimeterx_via_network_url() -> None:
    by_vendor = _match_signatures(
        cookies={},
        headers={},
        script_srcs=[],
        network_urls=["https://client.px-cloud.net/PXxxxxx/main.min.js"],
        body_text="",
    )
    assert "PerimeterX/HUMAN" in by_vendor


def test_pws_attributed_to_perimeterx() -> None:
    """Server: PWS/8.x — Сам по себе средняя улика, относим к PerimeterX (PWS = PX Web Server)."""
    by_vendor = _match_signatures(
        cookies={},
        headers={"server": "PWS/8.3.1.0.8"},
        script_srcs=[],
        network_urls=[],
        body_text="",
    )
    assert "PerimeterX/HUMAN" in by_vendor
    # 50 базовых; не дотягивает до 90 (cookie), поэтому detect() триггернёт deep
    assert by_vendor["PerimeterX/HUMAN"].score == 50


def test_perimeterx_via_x_px_header() -> None:
    """x-px — это серверный verdict-header PerimeterX, самая надёжная улика."""
    by_vendor = _match_signatures(
        cookies={},
        headers={"x-px": "ht PS-LAX-04uTv37LAX"},
        script_srcs=[],
        network_urls=[],
        body_text="",
    )
    assert "PerimeterX/HUMAN" in by_vendor
    assert by_vendor["PerimeterX/HUMAN"].score >= 95


def test_perimeterx_via_via_header() -> None:
    """via: PS-LAX-... — edge-node prefix PerimeterX."""
    by_vendor = _match_signatures(
        cookies={},
        headers={"via": "1.1 PS-LAX-04uTv37:3 (W)"},
        script_srcs=[],
        network_urls=[],
        body_text="",
    )
    assert "PerimeterX/HUMAN" in by_vendor


def test_casher35_full_response_headers_block() -> None:
    """Полный набор заголовков, который мы видели на casher35.win (anti-bot block)."""
    by_vendor = _match_signatures(
        cookies={},
        headers={
            "server": "PWS/8.3.1.0.8",
            "via": "1.1 PS-LAX-04uTv37:3 (W)",
            "x-px": "ht PS-LAX-04uTv37LAX",
            "x-ws-request-id": "6a063d3c_PS-LAX-04uTv37_32792-49328",
            "ws-action": "com",
        },
        script_srcs=[],
        network_urls=[],
        body_text="<html><body>Sorry, you have been blocked</body></html>",
    )
    assert "PerimeterX/HUMAN" in by_vendor
    assert by_vendor["PerimeterX/HUMAN"].score == 100


def test_score_caps_at_100() -> None:
    """Несколько срабатываний у одного vendor не должны выдать > 100."""
    by_vendor = _match_signatures(
        cookies={"_pxhd": "1", "_pxvid": "2", "_pxff_token": "3"},
        headers={},
        script_srcs=["https://x.px-cloud.net/a.js", "https://x.perimeterx.net/b.js"],
        network_urls=["https://y.px-cloud.net/c"],
        body_text="please verify you are human",
    )
    assert by_vendor["PerimeterX/HUMAN"].score == 100


def test_script_src_regex_handles_attrs_around_src() -> None:
    html = """
    <script async  defer
        type="text/javascript"
        src='https://js.hcaptcha.com/1/api.js'
        crossorigin="anonymous"></script>
    """
    srcs = [m.group(1) for m in SCRIPT_SRC_RE.finditer(html)]
    assert srcs == ["https://js.hcaptcha.com/1/api.js"]


def test_header_case_insensitive() -> None:
    by_vendor = _match_signatures(
        cookies={},
        headers={"X-DataDome": "value", "Server": "cloudflare"},
        script_srcs=[],
        network_urls=[],
        body_text="",
    )
    assert "DataDome" in by_vendor
    assert "Cloudflare BM" in by_vendor
