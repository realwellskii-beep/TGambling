# Roadmap

Поэтапное наращивание функционала поверх MVP.

## v0.1 — MVP (this commit)

- [x] Telethon discovery (глобальный поиск + чтение каналов).
- [x] URL extraction из текста сообщений.
- [x] SQLite-storage: каналы, сообщения, URL, домены.
- [x] CLI: `crawl`, `channels`, `domains`.
- [x] Offline-fixture-режим для тестов и демо.
- [x] Базовые pytest-тесты.

## v0.2 — Альтернативные discovery-источники

- [ ] **TGStat API клиент.** Search-запросы по seed-брендам, нормализация в наш `DiscoveredChannel`. Расширяет охват с десятков до тысяч каналов на запрос.
- [ ] **Lyzem.com скрейпер** (резерв; бесплатно).
- [ ] **Дедупликация между источниками** (один и тот же канал из разных source'ов).
- [ ] **Source weighting:** канал, найденный N источниками, получает больший приоритет в очереди review.

## v0.3 — Domain-side discovery

- [ ] **RKN ingester** — ежедневная загрузка `vigruzki.rkn.gov.ru`-дампа. Используется как seed-корпус и для daily-delta.
- [ ] **CT-log стримлер** (crt.sh / Censys). Фильтр по casino-regex. Каждый новый домен → reverse-lookup в БД сообщений: «упоминался ли он?». Если да — связка готова без краулинга.
- [ ] **Forward/mention граф каналов** — извлечение `fwd_from`, `@mention`, `t.me/+...` из сообщений → расширение списка кандидатов.

## v0.4 — Glubinniy анализ URL и landing-page

- [ ] **Resolver редиректов** — HEAD + headless Chrome (с лимитом ≤5 hops, sandbox), разворачивает shortlinks (bit.ly, cutt.ly, vk.cc), JS-редиректы и параметризованные ссылки.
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
