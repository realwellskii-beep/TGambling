"""Каталог сигнатур известных bot-management / WAF / captcha-стеков.

Каждая `Signature` описывает один признак: cookie-имя, response-header, src
загружаемого скрипта, URL-подстрока сетевого запроса, либо regex на теле
HTML. При срабатывании сигнатуры её `confidence` суммируется в score
конкретного `vendor` (см. `detector.py`).

Источники по wire-format каждого стека:
- PerimeterX/HUMAN: https://docs.perimeterx.com (cookies `_px*`,
  скрипты `*.px-cloud.net`, host `captcha-delivery.com`).
- DataDome: https://docs.datadome.co (cookie `datadome`,
  header `x-datadome`, скрипты `js.datadome.co`).
- Cloudflare Bot Mgmt / Turnstile: cookies `__cf_bm`, `cf_clearance`;
  header `cf-mitigated`; скрипт `challenges.cloudflare.com`.
- Akamai Bot Manager: cookies `_abck`, `bm_sz`, `bm_sv`, `ak_bmsc`;
  header `X-Akamai-Transformed`.
- Imperva Incapsula: cookies `visid_incap_*`, `incap_ses_*`;
  headers `X-CDN: Incapsula`, `X-Iinfo`.
- Kasada: response-headers `x-kpsdk-*`; cookies `KP_UIDz*`;
  скрипты `*.kasada.io`.
- F5/Shape: cookies `TS01...` (hex-suffix), `TSPD_*`.
- AWS WAF: cookie `aws-waf-token`; header `x-amzn-waf-action`.
- Geetest / go-captcha (GravityGroup): скрипты `*.geetest.com`,
  DOM-маркеры `gc-wrapper`, `gc-drag-block`.
- hCaptcha / reCAPTCHA / Arkose: одноимённые домены скриптов.

Низкая по confidence сигнатура `Server: PWS/8.x` оставлена как weak
hint — она встречалась у наших casher35-проб, но строгим маркером
конкретного стека не является.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Signature:
    vendor: str
    category: str  # bot_management | captcha | waf
    confidence: int  # 0-100, вклад в score при срабатывании
    description: str
    cookie_re: re.Pattern[str] | None = None
    header_name: str | None = None  # case-insensitive
    header_value_re: re.Pattern[str] | None = None
    script_url_substring: str | None = None  # match against <script src=...>
    network_url_substring: str | None = None  # match against любой network request
    body_text_re: re.Pattern[str] | None = None


SIGNATURES: list[Signature] = [
    # --- PerimeterX / HUMAN ---
    Signature(
        vendor="PerimeterX/HUMAN",
        category="bot_management",
        confidence=90,
        description="_px* cookie (PerimeterX session/visitor/device)",
        cookie_re=re.compile(r"^_px[a-z0-9_]*$", re.I),
    ),
    Signature(
        vendor="PerimeterX/HUMAN",
        category="bot_management",
        confidence=85,
        description="px-cloud.net script (PerimeterX sensor)",
        script_url_substring="px-cloud.net",
    ),
    Signature(
        vendor="PerimeterX/HUMAN",
        category="bot_management",
        confidence=85,
        description="perimeterx.net script",
        script_url_substring="perimeterx.net",
    ),
    Signature(
        vendor="PerimeterX/HUMAN",
        category="bot_management",
        confidence=80,
        description="px-cloud network request",
        network_url_substring="px-cloud.net",
    ),
    Signature(
        vendor="PerimeterX/HUMAN",
        category="bot_management",
        confidence=70,
        description="PX block/challenge body text",
        body_text_re=re.compile(r"perimeterx|please verify you are human|px-captcha", re.I),
    ),
    Signature(
        vendor="PerimeterX/HUMAN",
        category="bot_management",
        confidence=95,
        description="x-px response header (PerimeterX enforcer verdict)",
        header_name="x-px",
    ),
    Signature(
        vendor="PerimeterX/HUMAN",
        category="bot_management",
        confidence=85,
        description="via: PS-* node-id (PerimeterX edge node)",
        header_name="via",
        header_value_re=re.compile(r"\bPS-[A-Z]{2,4}-[A-Za-z0-9]+", re.I),
    ),
    Signature(
        vendor="PerimeterX/HUMAN",
        category="bot_management",
        confidence=75,
        description="x-ws-request-id (PerimeterX/PWS WS-stack request ID)",
        header_name="x-ws-request-id",
    ),
    Signature(
        vendor="PerimeterX/HUMAN",
        category="bot_management",
        confidence=70,
        description="ws-action response header (PerimeterX/PWS)",
        header_name="ws-action",
    ),
    Signature(
        vendor="PerimeterX/HUMAN",
        category="bot_management",
        confidence=70,
        description="PerimeterX standard block page (Sorry, you have been blocked + Request-ID + Your IP)",
        body_text_re=re.compile(
            r"Sorry,\s*you\s*have\s*been\s*blocked|您的请求被阻断了", re.I
        ),
    ),

    # --- DataDome ---
    Signature(
        vendor="DataDome",
        category="bot_management",
        confidence=90,
        description="datadome cookie",
        cookie_re=re.compile(r"^datadome$", re.I),
    ),
    Signature(
        vendor="DataDome",
        category="bot_management",
        confidence=85,
        description="X-DataDome response header",
        header_name="x-datadome",
    ),
    Signature(
        vendor="DataDome",
        category="bot_management",
        confidence=80,
        description="datadome.co script",
        script_url_substring="datadome.co",
    ),
    Signature(
        vendor="DataDome",
        category="bot_management",
        confidence=80,
        description="js.datadome.co network request",
        network_url_substring="datadome.co",
    ),
    Signature(
        vendor="DataDome",
        category="bot_management",
        confidence=75,
        description="captcha-delivery.com (DataDome/PX shared captcha host)",
        network_url_substring="captcha-delivery.com",
    ),

    # --- Cloudflare Bot Management / Turnstile ---
    Signature(
        vendor="Cloudflare BM",
        category="bot_management",
        confidence=85,
        description="__cf_bm cookie (Cloudflare Bot Manager)",
        cookie_re=re.compile(r"^__cf_bm$", re.I),
    ),
    Signature(
        vendor="Cloudflare BM",
        category="bot_management",
        confidence=80,
        description="cf_clearance cookie (passed CF challenge)",
        cookie_re=re.compile(r"^cf_clearance$", re.I),
    ),
    Signature(
        vendor="Cloudflare BM",
        category="bot_management",
        confidence=75,
        description="cf-mitigated response header (challenge issued)",
        header_name="cf-mitigated",
    ),
    Signature(
        vendor="Cloudflare BM",
        category="bot_management",
        confidence=40,
        description="Server: cloudflare (weak — CF is on every CF site)",
        header_name="server",
        header_value_re=re.compile(r"cloudflare", re.I),
    ),
    Signature(
        vendor="Cloudflare Turnstile",
        category="captcha",
        confidence=85,
        description="challenges.cloudflare.com Turnstile script",
        script_url_substring="challenges.cloudflare.com",
    ),
    Signature(
        vendor="Cloudflare Turnstile",
        category="captcha",
        confidence=80,
        description="cf-turnstile element / sitekey in body",
        body_text_re=re.compile(r"cf-turnstile|turnstile[_-]?sitekey", re.I),
    ),

    # --- Akamai Bot Manager ---
    Signature(
        vendor="Akamai BM",
        category="bot_management",
        confidence=90,
        description="_abck cookie (Akamai sensor data)",
        cookie_re=re.compile(r"^_abck$", re.I),
    ),
    Signature(
        vendor="Akamai BM",
        category="bot_management",
        confidence=80,
        description="bm_sz / bm_sv / ak_bmsc cookies",
        cookie_re=re.compile(r"^(bm_sz|bm_sv|ak_bmsc)$", re.I),
    ),
    Signature(
        vendor="Akamai BM",
        category="bot_management",
        confidence=75,
        description="X-Akamai-Transformed response header",
        header_name="x-akamai-transformed",
    ),

    # --- Imperva Incapsula ---
    Signature(
        vendor="Imperva",
        category="bot_management",
        confidence=90,
        description="visid_incap_* / incap_ses_* cookies",
        cookie_re=re.compile(r"^(visid_incap|incap_ses|nlbi)_", re.I),
    ),
    Signature(
        vendor="Imperva",
        category="bot_management",
        confidence=80,
        description="X-CDN: Incapsula response header",
        header_name="x-cdn",
        header_value_re=re.compile(r"incapsula", re.I),
    ),
    Signature(
        vendor="Imperva",
        category="bot_management",
        confidence=75,
        description="X-Iinfo Imperva response header",
        header_name="x-iinfo",
    ),

    # --- Kasada ---
    Signature(
        vendor="Kasada",
        category="bot_management",
        confidence=85,
        description="x-kpsdk-ct response header",
        header_name="x-kpsdk-ct",
    ),
    Signature(
        vendor="Kasada",
        category="bot_management",
        confidence=85,
        description="x-kpsdk-cd response header",
        header_name="x-kpsdk-cd",
    ),
    Signature(
        vendor="Kasada",
        category="bot_management",
        confidence=80,
        description="ips.js (Kasada sensor)",
        script_url_substring="/ips.js",
    ),
    Signature(
        vendor="Kasada",
        category="bot_management",
        confidence=80,
        description="KP_UIDz cookies",
        cookie_re=re.compile(r"^KP_UIDz", re.I),
    ),

    # --- F5 / Shape Security ---
    Signature(
        vendor="F5/Shape",
        category="bot_management",
        confidence=75,
        description="TS01... / TSPD / TSREQ cookies (BIG-IP / Shape)",
        cookie_re=re.compile(r"^(TS[0-9a-f]{8,}|TSPD_|TSREQ)", re.I),
    ),

    # --- AWS WAF ---
    Signature(
        vendor="AWS WAF",
        category="waf",
        confidence=85,
        description="aws-waf-token cookie",
        cookie_re=re.compile(r"^aws-waf-token$", re.I),
    ),
    Signature(
        vendor="AWS WAF",
        category="waf",
        confidence=70,
        description="x-amzn-waf-action response header",
        header_name="x-amzn-waf-action",
    ),

    # --- Captcha widgets ---
    Signature(
        vendor="Geetest",
        category="captcha",
        confidence=90,
        description="geetest.com script",
        script_url_substring="geetest.com",
    ),
    Signature(
        vendor="Geetest (go-captcha / gc-wrapper)",
        category="captcha",
        confidence=85,
        description="gc-wrapper / gc-drag-block / go-captcha markers in DOM",
        body_text_re=re.compile(r"gc-wrapper|gc-drag-block|go-captcha", re.I),
    ),
    Signature(
        vendor="hCaptcha",
        category="captcha",
        confidence=90,
        description="hcaptcha.com script",
        script_url_substring="hcaptcha.com",
    ),
    Signature(
        vendor="hCaptcha",
        category="captcha",
        confidence=80,
        description="hcaptcha.com network request",
        network_url_substring="hcaptcha.com",
    ),
    Signature(
        vendor="reCAPTCHA",
        category="captcha",
        confidence=90,
        description="google.com/recaptcha script",
        script_url_substring="recaptcha",
    ),
    Signature(
        vendor="reCAPTCHA",
        category="captcha",
        confidence=70,
        description="g-recaptcha element in body",
        body_text_re=re.compile(r"g-recaptcha", re.I),
    ),
    Signature(
        vendor="Arkose Labs (FunCaptcha)",
        category="captcha",
        confidence=90,
        description="arkoselabs.com script",
        script_url_substring="arkoselabs.com",
    ),
    Signature(
        vendor="Arkose Labs (FunCaptcha)",
        category="captcha",
        confidence=80,
        description="funcaptcha.com network request",
        network_url_substring="funcaptcha.com",
    ),

    # --- Server: PWS/8.x ---
    # Наблюдали на casher35.win в паре с x-px / via PS-* — это edge-сервер стека PerimeterX (PWS = PerimeterX Web Server).
    Signature(
        vendor="PerimeterX/HUMAN",
        category="bot_management",
        confidence=50,
        description="Server: PWS/8.x (PerimeterX edge web server)",
        header_name="server",
        header_value_re=re.compile(r"^PWS/\d", re.I),
    ),
]
