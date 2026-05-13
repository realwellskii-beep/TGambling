# TGambling

> Detector of online-casino channels and their mirror domains in Telegram.

Прототип под задачу: найти в публичном Telegram каналы, которые продвигают онлайн-казино, и вытащить из них список доменов (включая зеркала) для последующей блокировки.

Текущий статус — **MVP / v0.1**. Архитектура заложена под пошаговое расширение (см. [`docs/roadmap.md`](docs/roadmap.md)).

## Что уже работает

- **Discovery** через глобальный поиск Telegram (Telethon, user-аккаунт): для каждого бренда из seed-файла находит публичные каналы.
- **Scrape** последних N сообщений каждого найденного канала.
- **URL extraction** — регулярки по http(s)-ссылкам и голым доменам, плюс `tldextract` для устойчивости к экзотическим TLD (`.bet`, `.casino`, `.top`, `.click`, `.xyz`, …).
- **Storage** — SQLite (один файл) с нормализованной схемой `channels / messages / extracted_urls / domains`.
- **CLI** — `tgambling crawl`, `tgambling resolve`, `tgambling ct-poll`, `tgambling rkn-check`, `tgambling dns-check`, `tgambling export`, `tgambling channels`, `tgambling domains`, `tgambling web`.
- **Offline-режим** на фикстурах — pipeline можно гонять без TG-сессии (полезно для тестов и демонстраций).
- **RKN-чекер** — кросс с реестром `zapret-info/z-i` (982K доменов + wildcard'ы): отмечает, какие из наших доменов уже заблокированы.
- **DNS-чекер** — async-резолв всех доменов через 8.8.8.8/1.1.1.1: отделяет живые от NXDOMAIN.
- **Web UI** (FastAPI + HTMX) — дашборд, фильтруемая таблица доменов, карточка домена с историей crt.sh-сертификатов, ручной запуск джоб (crawl/resolve/ct-poll/rkn-check/dns-check), экспорт CSV. См. ниже.

## Web-UI

```bash
pip install -e ".[web]"
WEB_USER=admin WEB_PASS=$(openssl rand -hex 16) tgambling web --host 0.0.0.0 --port 8080
```

Страницы: `/` (дашборд), `/domains` (таблица с фильтрами по бренду/RKN/DNS/source), `/domains/{name}` (карточка домена + история SSL-сертификатов из crt.sh), `/channels`, `/jobs` (ручной запуск всех CLI-команд через UI). REST-API: `/api/stats`, `/api/domains`. Экспорт: `/export/domains.csv`.

В production-deploy на сервере см. `deploy/install.sh` + `deploy/systemd/*.{service,timer}` + `deploy/nginx.conf.example` (с HTTPS через certbot).

## Чего пока нет (см. roadmap)

- TGStat / Lyzem как альтернативный/дополнительный источник (масштабнее, чем native-search).
- Резолвинг shortlinks с реальным Playwright (для Cloudflare-блокированных сокращалок).
- Fingerprint лендинга (favicon hash, SSL SAN, operatorId, TG-контакт поддержки).
- LLM-классификатор (DeepSeek / Sonnet) для каналов с шумом.
- Mirror clustering (DBSCAN по техническим признакам).
- Оператор-бот (aiogram) для review-очереди.

Эти модули добавляются инкрементально без изменения ядра. Контракт — `DiscoverySource` в [`tgambling/discovery/base.py`](tgambling/discovery/base.py).

## Быстрый старт

### 1. Установить зависимости

Нужен Python 3.10+.

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

### 2. Конфигурация

```bash
cp .env.example .env
```

Креды Telegram-аккаунтов в `.env` **больше не нужны** — для боевого режима используем пул tdata-аккаунтов с per-account прокси (см. ниже). Переменные `TG_API_ID` / `TG_API_HASH` / `TG_PHONE` остаются как fallback для редкого `--format=session` (без tdata).

### 3. Запуск

**Оффлайн (на фикстурах, без TG):**

```bash
tgambling crawl --mode fixture
tgambling channels
tgambling domains
```

Должно вывести 2 канала из `data/fixtures/sample_messages.json` и 4 «казино-домена».

**Боевой режим (требует tdata-аккаунты + по одному static residential ISP-прокси на аккаунт):**

```bash
# 1) Положите папки tdata в accounts/<name>/tdata/<files...>
# 2) Зарегистрируйте каждый аккаунт в пуле:
tgambling accounts add --name acc01 \
    --tdata accounts/acc01/tdata \
    --proxy 'socks5://USER:PASS@residential.iproxy.io:12321'
# (proxy-change-url НЕ задаём — у static residential IP закреплён за нами,
#  ротация не нужна и скорее настораживает anti-fraud.)

# 3) Проверьте, что аккаунт авторизован:
tgambling accounts test --name acc01
# OK: @username (id=12345678, name='...')

# 4) Повторите для остальных 9 аккаунтов, затем:
tgambling crawl --mode telethon
```

Pipeline пройдёт по всем `brand × query` из `data/seed_brands.yml`, на каждый запрос возьмёт следующий доступный аккаунт из пула (round-robin по `last_used_at`), прочитает по `MESSAGES_PER_CHANNEL` (по умолчанию 200) последних сообщений из каждого канала.

### Anti-ban механика

См. полное описание в [`docs/architecture.md`](docs/architecture.md), раздел «Anti-ban». Кратко в v0.1.1 уже работает:

- **Пул аккаунтов** с round-robin выбором (`tgambling accounts list`).
- **tdata-loader через opentele** с флагом `UseCurrentSession` — сохраняет device-fingerprint живого Telegram Desktop, что критично для anti-fraud.
- **Static residential SOCKS5-прокси per-account** (1 аккаунт = 1 закреплённый ISP-IP, никакой ротации; именно так живёт настоящий пользователь TG).
- **Суточные квоты:** `daily_searches=150`, `daily_channels=100`, `daily_messages=5000` на аккаунт; сбрасываются на UTC-полночь.
- **FloodWaitError:** короткий (<60с) — `sleep` в месте; длинный — аккаунт уходит в cooldown до `now+e.seconds`.
- **PeerFloodError:** soft-ban за «спам-поведение»; cooldown 6 часов; 3 PeerFlood'а подряд → BANNED. На мобильных прокси с `--proxy-change-url` дополнительно дёргается HTTP-API смены IP (не нужно для static residential).
- **AuthKeyError / UserDeactivatedError:** терминальный BANNED, аккаунт больше не выбирается.
- **Persistence**: всё состояние пула в SQLite (`accounts` table), переживает рестарты — без этого можно сразу влететь в hard-ban.

#### Какие прокси брать

Рекомендация по умолчанию — **static residential ISP**, по одному IP на аккаунт. Конкретные провайдеры:

- **IPRoyal Static Residential ISP** — ~$1.80/IP/мес, минимум 1 IP, есть RU/CIS-пул (МТС/Билайн/Ростелеком ASN). Top pick по соотношению цена/качество.
- **Oxylabs ISP Proxies** — ~$1.60/IP/мес, но минимум 100 IP подписка. Имеет смысл от 50+ аккаунтов.
- **Proxyseller** — ~250 ₽/IP/мес, оплата ₽ напрямую, RU/CIS-фокус. Альтернатива если IPRoyal по карте не получается оплатить.

Мобильные прокси с авторотацией (`iproxy.online`, `mobileproxy.space`) для read-only сценария **избыточны** — реальный пользователь не меняет IP каждые 30 минут, и для anti-fraud это скорее красный флаг, чем камуфляж. Используйте мобильные только если планируете массовый join каналов (>50/день на аккаунт).

### 4. Посмотреть результат

```bash
tgambling channels list                  # сводка по найденным каналам
tgambling channels add @username1 @u2    # добавить каналы в отслеживание вручную
tgambling channels export --format txt   # выгрузить @usernames

tgambling lyzem-discover                 # бесплатная альтернатива TGStat —
                                         # ищем каналы через Lyzem.com и
                                         # помечаем их как added_by='lyzem'.
                                         # На следующем `crawl` пайплайн
                                         # автоматически их проскрейпит.

tgambling domains --limit 100            # топ доменов по упоминаниям
tgambling resolve --limit 200            # размотать bit.ly/clck.ru/... до финального домена
tgambling ct-poll                        # пуллим crt.sh по 18 брендовым keyword'ам
tgambling rkn-check                      # отметить, какие домены уже в реестре РКН
tgambling dns-check                      # проверить, какие домены живые

# Фильтрованный экспорт:
tgambling export                                              # все домены, CSV полный
tgambling export --content ips --format txt --out ips.txt     # только IP
tgambling export --content domains --rkn no --dns alive       # только «активные угрозы»
tgambling export --brand 1win --content domains --format txt  # только зеркала 1win

sqlite3 data/runtime/tgambling.db        # любые произвольные SQL-запросы
```

### Web UI

```bash
WEB_USER=admin WEB_PASS=$(openssl rand -hex 16) tgambling web --host 127.0.0.1 --port 8080
# открыть http://127.0.0.1:8080
```

Из UI работают: дашборд, фильтруемая таблица доменов с экспортом
(csv|txt × full|domains|ips), карточка домена с историей сертификатов,
список каналов с возможностью **ручного добавления** (`+ добавить`) и
экспортом (csv|txt; manual-only); страница Jobs запускает crawl /
resolve / ct-poll / rkn-check / dns-check и показывает прогресс
с автообновлением. После crawl/resolve/ct-poll автоматически
прогоняется **rkn-check** — новые домены сразу получают статус.

## Структура проекта

```
TGambling/
├── tgambling/
│   ├── config.py            # загрузка .env и seed_brands.yml
│   ├── storage.py           # SQLite-схема + CRUD
│   ├── url_extractor.py     # URL/домены из текста сообщений
│   ├── pipeline.py          # оркестрация: source → extract → store
│   ├── cli.py               # точка входа: tgambling ...
│   └── discovery/
│       ├── base.py          # контракт DiscoverySource
│       ├── telethon_src.py  # глобальный поиск + чтение каналов
│       └── fixtures.py      # оффлайн-источник на JSON
├── data/
│   ├── seed_brands.yml      # бренды казино + поисковые запросы
│   └── fixtures/
│       └── sample_messages.json
├── tests/
│   ├── test_url_extractor.py
│   └── test_pipeline_fixture.py
├── docs/
│   ├── architecture.md      # подробное видение, источники, кластеризация
│   └── roadmap.md           # что добавляем по этапам
└── pyproject.toml
```

## Тесты

```bash
pytest
```

Тесты гоняют URL-extractor и полный end-to-end pipeline на оффлайн-фикстуре — никаких внешних сетевых вызовов, заходит в CI.

## Безопасность и legal

- `.session`-файлы Telethon содержат **полный токен авторизации** на user-аккаунт. Не коммитьте их в git и не шарьте.
- `.env` тоже не коммитим (см. `.gitignore`).
- Использование user-аккаунтов Telethon формально нарушает ToS Telegram (раздел про automated clients). На практике повсеместно применяется в индустрии Telegram-аналитики, но риск бана аккаунта существует. На MVP — используем один аккаунт, в боевом режиме — пул с ротацией.
- Юридический контур (РФ-ЮЛ для работы с РКН / международная компания) — обсуждается отдельно, см. `docs/architecture.md` раздел 7.

## Roadmap

См. [`docs/roadmap.md`](docs/roadmap.md). Кратко:

- **v0.2** — TGStat API + Lyzem как дополнительные discovery-источники.
- **v0.3** — Certificate Transparency stream + reverse-search в TG.
- **v0.4** — резолвинг редиректов, fingerprint лендинга (favicon, SSL SAN, operatorId).
- **v0.5** — mirror clustering (DBSCAN).
- **v0.6** — LLM-классификатор каналов.
- **v0.7** — Next.js admin UI + aiogram-бот для оператора.

## Лицензия

Proprietary. Все права принадлежат @wellskii.
