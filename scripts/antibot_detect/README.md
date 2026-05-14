# antibot_detect

Stand-alone модуль для определения **anti-bot / WAF / captcha-стека** на любом URL.

Один пакет — одна папка `scripts/antibot_detect/`. Не зависит от остального кода
`tgambling`, переносится в родительский репо (`wellskii/TGambling`) копированием
папки + добавлением одной строчки в `pyproject.toml` (httpx).

**Что умеет:**
1. **Детект anti-bot/WAF/captcha** на URL (single или батч).
2. **Кластеризация доменов в операторские группы** по техническим
   отпечаткам (DNS/ASN/TLS-cert/favicon/HTML-head/PerimeterX node).
   Цель: понять, сколько на самом деле независимых backend’ов за N доменами
   — зеркала обычно делят risk-score и blacklist’ы.

## Что детектится (Bot-mgmt / WAF / Captcha)

| Vendor | Что находим |
|---|---|
| **PerimeterX / HUMAN** | cookies `_px*`, заголовки `x-px`, `via: PS-*`, `x-ws-request-id`, `ws-action`, `server: PWS/8.x`, сетевые `*.px-cloud.net`/`*.perimeterx.net`, body-маркер «Sorry, you have been blocked». |
| **DataDome** | cookie `datadome`, header `x-datadome`, скрипты `js.datadome.co`, host `captcha-delivery.com`. |
| **Cloudflare BM / Turnstile** | cookies `__cf_bm`, `cf_clearance`; header `cf-mitigated`; скрипт `challenges.cloudflare.com`. |
| **Akamai BM** | cookies `_abck`, `bm_sz`, `bm_sv`, `ak_bmsc`; header `X-Akamai-Transformed`. |
| **Imperva Incapsula** | cookies `visid_incap_*`, `incap_ses_*`, `nlbi_*`; headers `X-CDN: Incapsula`, `X-Iinfo`. |
| **Kasada** | headers `x-kpsdk-ct`, `x-kpsdk-cd`; cookies `KP_UIDz`; скрипт `ips.js`. |
| **F5 / Shape** | cookies `TS01...`, `TSPD_*`, `TSREQ`. |
| **AWS WAF** | cookie `aws-waf-token`; header `x-amzn-waf-action`. |
| **Geetest / go-captcha (GravityGroup)** | скрипты `*.geetest.com`, DOM-маркеры `gc-wrapper`, `gc-drag-block`. |
| **hCaptcha** | скрипты `*.hcaptcha.com`. |
| **reCAPTCHA** | скрипты `recaptcha`. |
| **Arkose Labs (FunCaptcha)** | скрипты `*.arkoselabs.com`, `*.funcaptcha.com`. |

Полный каталог сигнатур — `signatures.py`.

## Кластеризация — как и по чему группируем

Union-Find по сильным техническим ключам: если у двух доменов совпал *хоть
один* из этих ключей — они в одном кластере.

| Ключ | Откуда берётся | Почему сильный |
|---|---|---|
| `tls_spki_sha256` | SHA256 SubjectPublicKeyInfo TLS-серта | Публичный ключ переживает ротацию серта. Один ключ на несколько доменов = один оператор почти всегда. |
| `favicon_sha256` | `GET /favicon.ico` | Операторы редко меняют favicon между зеркалами. |
| `html_head_sha256` | SHA256 нормализованного `<head>` (убраны nonce/csrf/timestamps/build-hashes) | Один и тот же фронт выдаёт почти идентичный head. |
| `px_node_id` | `via: PS-LAX-04uTv37:3` / `x-px: ht PS-LAX-04uTv37LAX` | Одна PerimeterX-нода обслуживает один операторский license. |
| `tls_san` overlap | DNS-SAN список серта | Общий SAN (отличный от hostnames этой пары) = общий cert = общий владелец. |
| `ip_v4` overlap | A-record | Объединяет только если IP делят ≤ 5 доменов (при большем — это CDN edge). |

Слабые сигналы (`asn`, `cf_ray_dc`, `tls_issuer_cn`) в merge не участвуют, но
сохраняются в отчёте.

`shared_risk` кластера:
- **high** — объединение произошло по `tls_spki` / `favicon` / `html_head` /
  `px_node`. Это значит *один backend / один license bot-mgmt* — risk-score и
  blacklist делится.
- **medium** — только по IP / SAN-overlap. IP может быть shared-CDN; SAN
  однозначнее — но это всё равно один владелец cert’а.
- **isolated** — домен один в кластере, ничего не пересекается.

## Установка

В виртуалке проекта:

```bash
pip install httpx cryptography dnspython h2   # h2 — опционально (HTTP/2 fingerprint)
pip install playwright                          # опционально, для --deep
playwright install chromium                     # если используется --deep
```

Всё это уже есть в `pyproject.toml [dev]` — достаточно `pip install -e ".[dev]"`.

> `cryptography` нужен для парсинга TLS-сертификатов (SAN/SPKI). Без него
> network-проба всё равно работает, но без SAN/SPKI кластеризация слабее.

## Использование

### Одиночный URL

```bash
# Быстро (только HTTP-проба, без Playwright)
python scripts/antibot_detect/cli.py https://casher35.win/en --no-deep

# С doseep (нужно когда fast не дал уверенного ответа)
python scripts/antibot_detect/cli.py https://example.com --deep

# Через прокси
python scripts/antibot_detect/cli.py https://target.com --proxy http://user:pass@1.2.3.4:8000
```

### Батч

Файл `alive.txt` с URL по одному на строку (`#` — комментарий), параллельный прогон:

```bash
python scripts/antibot_detect/cli.py --batch alive.txt --out report.json --workers 8 --no-deep
```

В stderr — компактный human-summary по каждому URL. В `report.json` — полный JSON.

### Кластер режим

Для пачки URL собрать фингерпринты и слепить кластеры операторов:

```bash
python scripts/antibot_detect/cli.py \
  --batch alive.txt --cluster --workers 8 \
  --out clusters.json
```

В stderr — по каждому домену: `scanned <domain> status=... verdicts=[...]`.
В `clusters.json`:
```json
{
  "summary": {
    "total_domains": 153,
    "cluster_count": 28,
    "high_risk_clusters": 14,
    "medium_risk_clusters": 5,
    "isolated_or_low": 9
  },
  "clusters": [
    {
      "cluster_id": 1,
      "domains": ["casher35.win", "casher36.win", "casher-mirror.net"],
      "ip_v4": ["140.150.34.178"],
      "asns": ["AS54994 Meteverse Limited."],
      "tls_spki_sha256s": ["adbe899bf3c1e60f..."],
      "favicon_sha256s": ["abc..."],
      "px_node_ids": ["PS-LAX-04uTv37"],
      "bot_mgmt_top": {"PerimeterX/HUMAN": 100},
      "shared_risk": "high",
      "rationale": ["tls_spki:adbe899bf3c1e60f...", "favicon:abc..."]
    },
    ...
  ],
  "edges": [
    {"a": "casher35.win", "b": "casher36.win", "key": "tls_spki", "value": "adbe899bf3c1e60f..."},
    ...
  ],
  "per_domain": [ ... ]
}
```

**Как читать:**
- `cluster_count` — реальное число независимых backend’ов.
- `high_risk_clusters` — группы, в которых бан на одном зеркале = бан на всех
  в кластере.
- `rationale` каждого кластера — по каким ключам он объединён (можно
  верифицировать вручную).
- `edges` — весь список связей для forensic-анализа.

## Интерпретация output

Каждый verdict — это `(vendor, score, evidence[])`. `score` — сумма confidence
сработавших сигнатур этого vendor, capped at 100.

- `score >= 80` — практически точное попадание (одна-две сильные сигнатуры).
- `40 < score < 80` — есть улики, но желательно подтвердить deep-пробой.
- `score <= 40` — слабый сигнал (например, `Server: cloudflare` без `__cf_bm`).
- Пустой массив — известные стеки не задетектились. Это **не** значит «защиты нет»:
  возможно, она прячется за CDN-edge и проявится только при первом подозрительном
  запросе. Запускай `--deep`, чтобы поймать JS-emitted сетевые запросы.

Пример (фрагмент для `https://casher35.win/en`):

```json
{
  "url": "https://casher35.win/en",
  "fast_status": 200,
  "deep_used": false,
  "verdicts": [
    {
      "vendor": "PerimeterX/HUMAN",
      "category": "bot_management",
      "score": 100,
      "evidence": [
        {"signature": "x-px response header (PerimeterX enforcer verdict)",
         "signal_type": "header", "matched_value": "x-px: ht PS-LAX-04uTv37LAX"},
        {"signature": "via: PS-* node-id (PerimeterX edge node)",
         "signal_type": "header", "matched_value": "via: 1.1 PS-LAX-04uTv37:16 (W)"},
        ...
      ]
    }
  ]
}
```

## Ограничения и оговорки

- На одних HTTP-сигналах нельзя различить вендоры со 100% уверенностью. Некоторые
  стеки прячутся за CDN-edge (например, PerimeterX за Cloudflare-фронтом),
  активируются по риск-скору или показывают маркеры только после JS-инициализации.
- Поэтому детектор всегда возвращает **ranked list** — не единый verdict.
- Слабый сигнал (например, `Server: cloudflare`, `40 баллов`) — означает «CDN
  присутствует», а не «Bot Management включён». Активный Bot Management
  подтверждается сильными уликами вроде `__cf_bm` cookie или `cf-mitigated`.
- Fast-probe не видит cookies/network-запросы, которые ставит JS. Для PerimeterX/
  DataDome/Kasada это иногда критично — используй `--deep`.
- HTTP/2 fingerprint (`http2=True` в httpx) включается, только если установлен
  пакет `h2`. Без него детектор работает по HTTP/1.1.

## Как добавить новую сигнатуру

В `signatures.py` приписать в список `SIGNATURES` новый `Signature(...)`.
Любое одно signal-поле:

```python
Signature(
    vendor="MyVendor",
    category="bot_management",       # bot_management | captcha | waf
    confidence=85,                    # 0..100
    description="Что детектим, словами",
    cookie_re=re.compile(r"^mycookie", re.I),
    # или header_name="x-mything", header_value_re=...
    # или script_url_substring="myvendor.com"
    # или network_url_substring="myvendor.com"
    # или body_text_re=re.compile(r"my-marker", re.I)
),
```

Добавить unit-тест в `tests/test_antibot_detect.py` (offline, без сети).

## Перенос в родительский репозиторий

Чтобы скопировать модуль в `wellskii/TGambling`:

1. Скопировать каталог `scripts/antibot_detect/` целиком.
2. Скопировать `tests/test_antibot_detect.py`.
3. Убедиться, что `httpx>=0.27` есть в `[project.optional-dependencies] dev`
   (опционально — `httpx[http2]` для HTTP/2 fingerprint).
4. Если используется `--deep` — `playwright` должен быть установлен
   (`pip install playwright && playwright install chromium`).
5. Запустить `pytest tests/test_antibot_detect.py -q` для проверки.

Никаких других интеграций не нужно — модуль самодостаточный.

## Структура

```
scripts/antibot_detect/
├── __init__.py
├── README.md            # этот файл
├── signatures.py        # каталог known WAF / bot-mgmt / captcha сигнатур
├── http_probe.py        # быстрый GET без браузера (httpx)
├── browser_probe.py     # глубокий probe через Playwright (опциональный)
├── detector.py          # оркестратор anti-bot вердиктов
├── network.py           # DNS / TLS-cert / ASN / favicon пробы
├── fingerprint.py       # сборка фингерпринта для кластеринга
├── cluster.py           # Union-Find -> операторские группы
└── cli.py               # CLI (вкл. --cluster mode)

tests/
├── test_antibot_detect.py    # 21 тест на сигнатуры
└── test_antibot_cluster.py   # 15 тестов на fingerprint + cluster
```
