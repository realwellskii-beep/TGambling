# Roadmap

Поэтапное наращивание функционала поверх MVP.

## v0.1 — MVP

- [x] Telethon discovery (глобальный поиск + чтение каналов).
- [x] URL extraction из текста сообщений.
- [x] SQLite-storage: каналы, сообщения, URL, домены.
- [x] CLI: `crawl`, `channels`, `domains`.
- [x] Offline-fixture-режим для тестов и демо.
- [x] Базовые pytest-тесты.

## v0.1.1 — Anti-ban механика

- [x] Пул аккаунтов с round-robin, persistent cooldown в SQLite.
- [x] tdata-loader через `opentele` (сохраняет device-fingerprint).
- [x] Per-account SOCKS5/HTTP-прокси (через `python-socks`).
- [x] Обработка FloodWait/PeerFlood/Frozen/AuthKey — soft-ban → cooldown, hard-ban → BANNED.
- [x] Суточные квоты search/join/read на аккаунт.

## v0.1.2-3 — Полнота извлечения URL

- [x] Static residential ISP-прокси (рекомендация) вместо моб с ротацией.
- [x] Extract URL из inline-кнопок (KeyboardButtonUrl) и MessageEntityTextUrl — главный источник на казино-каналах.
- [x] Поддержка InputPeerChannel для безымянных каналов (entity-cache cross-account).

## v0.1.4 — Shortlink resolver

- [x] HEAD-resolve цепочек редиректов через aiohttp (с прокси пула).
- [x] Хранение цепочки `hops` — каждый промежуточный mirror-домен учитывается.
- [x] Поддержка bit.ly, clck.ru, lkhq.cc, gra.ph, rebrand.ly, short.gy и 15+ других.
- [x] Известное ограничение: short.gy / rebrand.ly блокируют датацентр-IP с 403.

## v0.2.0 — CT-logs discovery

- [x] crt.sh поллер по 18 брендовым keyword'ам.
- [x] Парсинг CN + SAN'ов, фильтр по keyword'у, dedupe через UNIQUE на crt_sh_id.
- [x] Retry на 502/503/504 (crt.sh регулярно overload'ится).
- [x] Хранение в ct_certificates / ct_domains + bump в общий `domains`.
- Реальный охват: 254 unique domains (90 TG + 160 CT, overlap = 0).

## v0.2.x — Что осталось от v0.2 плана

- [ ] **TGStat API клиент.** Search-запросы по seed-брендам, нормализация в наш `DiscoveredChannel`. Расширяет охват с десятков до тысяч каналов на запрос.
- [ ] **Lyzem.com скрейпер** (резерв; бесплатно).
- [ ] **Дедупликация между источниками** (один и тот же канал из разных source'ов).
- [ ] **Source weighting:** канал, найденный N источниками, получает больший приоритет в очереди review.

## v0.3 — Domain-side discovery (продолжение)

- [ ] **RKN ingester** — ежедневная загрузка `vigruzki.rkn.gov.ru`-дампа. Используется как seed-корпус и для daily-delta.
- [ ] **Forward/mention граф каналов** — извлечение `fwd_from`, `@mention`, `t.me/+...` из сообщений → расширение списка кандидатов.
- [ ] **CT-incremental streaming** через `id > MAX(crt_sh_id)` — переход от batch-pull'а к near-realtime.

## v0.4 — Glubinniy анализ URL и landing-page

- [ ] **Headless-resolver** — Playwright для shortlinks, заблокированных Cloudflare (short.gy, rebrand.ly).
- [ ] **Page fingerprinter:**
  - favicon hash (mmh3 / DHash),
  - SSL SAN-лист (через `openssl s_client` или CT-log lookup),
  - ASN/хостер (RDAP),
  - Wappalyzer-сигнатура (через Playwright + библиотеку wappalyzer),
  - TG-контакт поддержки в футере,
  - **operatorId игровых провайдеров** (parse `<iframe src>` Pragmatic/Evolution/Spribe/EGT).

## v0.5 — Mirror clustering + Postgres migration

- [ ] DBSCAN / union-find по техническим признакам → `OperatorCluster`.
- [ ] Любой новый домен, попадающий в существующий кластер, автоматически помечается как зеркало уже известного оператора.
- [ ] Миграция SQLite → Postgres (Alembic), сохранение совместимой схемы.

## v0.6 — LLM-классификатор

- [ ] DeepSeek (или Sonnet) для классификации каналов:
  - input: title + about + последние N постов (агрегированные),
  - output: `{is_casino: bool, confidence: float, brand_hint: str | null, reasoning: str}`.
- [ ] Vision-модель (DeepSeek-VL) для скринов лендингов в сомнительных случаях.
- [ ] Подмешивается в скор канала, не заменяет rules-pass.

## v0.7 — Operator UI / review queue

- [ ] **Next.js admin** (порт из TonOracul):
  - basic-auth middleware,
  - очередь review,
  - click-to-approve / reject,
  - экспорт CSV / RKN abuse-template / DNS RPZ-zone.
- [ ] **aiogram operator-bot** (тоже порт из TonOracul) — пуш «Канал @X — approve? [✓/✗]» в чат оператора, callback пишет в БД.

## v0.8+ — Резистентность и масштаб

- [ ] Пул Telethon-аккаунтов с автоматической ротацией на `FloodWaitError` / банах.
- [ ] Telegram Ads Library мониторинг (зеркала часто появляются там первыми).
- [ ] Распознавание follow-to-access / payment-gateway ботов в каналах.
- [ ] OCR изображений в постах (часто URL — на картинке, чтобы обойти текстовые фильтры).
- [ ] Zero-width / homoglyph deobfuscation в URL (`1XВ€T`, `1xbеt` с кириллической `е`).

## v0.8 — Drop-recon (PoC)

Сбор реквизитов дропов (телефоны/карты/СБП) с найденных alive-сайтов казино.

- [x] **Scaffold**: `scripts/dropoffs_poc/` — отдельная зона, не интегрирована в основную пайплайн-схему.
  - `recon_casher35.py` — full pipeline под casher35.win (registration → captcha → IMAP → cashier → методы).
  - `register_via_cdp.py` — подключение Playwright к видимому Chrome через CDP (`http://localhost:29229`) для human-in-the-loop капчи.
  - `captcha_solver.py` — OpenCV template-matching (4 метода, confidence до 0.93).
  - `rucaptcha_client.py` — rucaptcha.com `coordinates` API (баланс $300, ~$0.005/решение, 20-30 сек).
  - `email_verifier.py` — IMAP-полл для rambler-почт (16/40 рабочих).
  - `.secrets/emails.txt` — 40 rambler-аккаунтов (chmod 600, в `.gitignore`).
- [x] **Регистрация + капча** — координаты от rucaptcha 100% правильные (визуально проверено), но в DOM-trail mouse'а Geetest-вариант от GravityGroup детектит автоматизацию даже после stealth + Bezier + jitter. 5/6 drag-ов reject'ятся.
- [x] **State detection** — пять состояний после submit (`logged_in / email_taken / captcha_still / captcha_failed / form_closed`), hysteresis-логика подтверждения.
- [ ] **PerimeterX обход для casher35.win** — после ~30 попыток сайт глушит модалку капчи (overlay открывается и тут же закрывается, `dataImgs: 0`). Нужно либо ждать (часы), либо переключаться на свежие резидентные IP, либо подменять browser-fingerprint глубже (canvas/webgl/font noise).
- [ ] **Альтернативный путь — простые сайты.** Из 153 alive выбрать те, где НЕТ go-captcha/PerimeterX (HEAD + GET-проба), доказать pipeline там, потом возвращаться к casher35.
- [ ] **Human drag-trail recorder.** Записать с десктопа реальную траекторию курсора + timings (5-10 раз), реплеить один из них с джиттером на каждой регистрации. Координаты — от rucaptcha, trail — от человека. Минует humanness-check Geetest по архитектуре (это не имитация, а реальная человеческая запись). Хранить trails в `.secrets/drag_trails/*.json`.
- [ ] **Generic-адаптер.** Эвристики: `input[type=password]`, `button:has-text(пополн|депозит|cashier|deposit)`, `data-method`. После успеха на 2-3 простых — гонять на остальных.
- [ ] **Honeypot detection.** ×3 сессии с разных IP, сравнить реквизиты. Если совпадают на всех — статика; если ротация — нужно собирать многократно.
- [ ] **UI `/dropoffs`** — список (домен × метод × реквизит) + экспорт CSV + ручной запуск recon на один домен.

## Идеи (без приоритетов)

- [ ] **Раздельный пул прокси для TG vs не-TG воркеров.** Сейчас `proxy_uri` хранится на аккаунте и используется только Telethon'ом. Не-TG воркеры (`dns-check`, `resolve` shortlinks, alive-probe) ходят с локального IP сервера, что:
  - палит инфру (наш IP светится на каждой проверке десятков тысяч доменов),
  - не масштабируется (тысячи HEAD'ов с одного IP → rate-limit / ban от Cloudflare/etc),
  - не даёт смотреть на домены «как российский пользователь» (а это нужно для alive/RKN-блока).
  Решение: ввести второй пул `http_proxies` (отдельный от TG-пула), хранить в `accounts/proxies_http.txt` или в новой таблице `http_proxies`, ротировать в `tgambling.discovery.dns_check` и `tgambling.resolve`. Поддержать оба формата (`http://user:pass@ip:port`, `socks5://...`). Идея пришла после получения 200 RU-IP, которые блокируют MTProto (значит для TG бесполезны), но прекрасно подходят для не-TG-проб с российского exit-IP.

- [ ] **Country-aware probe.** Один и тот же домен может работать/не работать в зависимости от того, откуда смотришь. Логировать `alive=true/false` отдельно по странам (`alive_ru`, `alive_tr`, `alive_us`) → видим геоблокировки операторов. Использует тот же multi-proxy pool.

- [ ] **CLI `tgambling accounts disable <name>`.** Сейчас правим status вручную через SQL (`UPDATE accounts SET status='banned' WHERE name=...`). Когда аккаунт сдохнет или прокси протух — оператор должен иметь однострочник в CLI. См. `tgambling/cli.py`, рядом с `accounts add`/`list`/`test`.
