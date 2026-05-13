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

## Идеи (без приоритетов)

- [ ] **Раздельный пул прокси для TG vs не-TG воркеров.** Сейчас `proxy_uri` хранится на аккаунте и используется только Telethon'ом. Не-TG воркеры (`dns-check`, `resolve` shortlinks, alive-probe) ходят с локального IP сервера, что:
  - палит инфру (наш IP светится на каждой проверке десятков тысяч доменов),
  - не масштабируется (тысячи HEAD'ов с одного IP → rate-limit / ban от Cloudflare/etc),
  - не даёт смотреть на домены «как российский пользователь» (а это нужно для alive/RKN-блока).
  Решение: ввести второй пул `http_proxies` (отдельный от TG-пула), хранить в `accounts/proxies_http.txt` или в новой таблице `http_proxies`, ротировать в `tgambling.discovery.dns_check` и `tgambling.resolve`. Поддержать оба формата (`http://user:pass@ip:port`, `socks5://...`). Идея пришла после получения 200 RU-IP, которые блокируют MTProto (значит для TG бесполезны), но прекрасно подходят для не-TG-проб с российского exit-IP.

- [ ] **Country-aware probe.** Один и тот же домен может работать/не работать в зависимости от того, откуда смотришь. Логировать `alive=true/false` отдельно по странам (`alive_ru`, `alive_tr`, `alive_us`) → видим геоблокировки операторов. Использует тот же multi-proxy pool.

- [ ] **CLI `tgambling accounts disable <name>`.** Сейчас правим status вручную через SQL (`UPDATE accounts SET status='banned' WHERE name=...`). Когда аккаунт сдохнет или прокси протух — оператор должен иметь однострочник в CLI. См. `tgambling/cli.py`, рядом с `accounts add`/`list`/`test`.
