# AGENTS.md

Эта файл — операционный bootstrap для AI-агентов (Devin, Codex, Claude и т.п.),
работающих с этим репо. Прочти его до того, как начнёшь править код.

## TL;DR

- Python 3.10+. Используем `pip install -e ".[dev,web]"` в `.venv/`.
- Тесты: `pytest` (94 теста, ~3 секунды). Линтер: `ruff check`. Должны быть зелёные ДО коммита.
- Никаких telegram-api походов из тестов — всё через фикстуры или мок'и (`MagicMock` через `unittest.mock`).
- Прод-сервер крутится по адресу **https://tg.agentsova.ru** (IP 193.247.81.217). Перед тем как трогать прод — спроси юзера.
- Коммиты по-русски, в стиле существующих (`v0.7.0: <короткое>`). Текст PR — тоже по-русски, юзер русскоязычный.
- ВСЁ обсуждение с юзером ведётся **по-русски**.

## Структура репозитория

```
TGambling/
├── tgambling/                      # пакет
│   ├── cli.py                      # click-CLI (entry: `tgambling`)
│   ├── config.py                   # Config.load() — .env + seed_brands.yml
│   ├── pipeline.py                 # главный orchestrator (crawl)
│   ├── storage.py                  # SQLite schema + helpers
│   ├── url_extractor.py            # извлечение доменов из текста
│   ├── export.py                   # CSV/TXT экспорт корпуса
│   ├── accounts/                   # пул TG-аккаунтов
│   │   ├── manager.py              # AccountManager (lease/cooldown/quota)
│   │   ├── loader.py               # tdata → Telethon через opentele
│   │   ├── proxy.py                # парсинг proxy_uri → Telethon-tuple
│   │   └── base.py                 # dataclass'ы AccountConfig, etc.
│   ├── discovery/                  # источники discovery
│   │   ├── base.py                 # абстракция DiscoverySource
│   │   ├── telethon_src.py         # глобальный TG-search через user-аккаунт
│   │   ├── fixtures.py             # offline-режим для тестов
│   │   ├── ct_logs.py              # crt.sh polling по keyword'ам
│   │   ├── ct_runner.py            # CLI-обёртка для ct-poll
│   │   ├── lyzem.py + lyzem_runner.py  # Lyzem.com скрейпер (бесплатная альтернатива TGStat)
│   │   ├── rkn.py                  # download реестра zapret-info/z-i
│   │   ├── rkn_mine.py             # mining РКН-корпуса (1.2M доменов) → новые бренды
│   │   └── dns_check.py            # async DNS-резолв всех доменов
│   ├── resolve/                    # raskrutka коротких ссылок (bit.ly/clck.ru/etc)
│   └── web/                        # FastAPI + HTMX UI
│       ├── app.py                  # роуты + auth (cookie + basic)
│       ├── jobs.py + job_funcs.py  # ручной запуск джоб через UI
│       ├── queries.py              # SQL для дашборда
│       ├── templates/              # Jinja2
│       └── static/
├── tests/                          # 94 теста pytest
├── data/
│   ├── seed_brands.yml             # 50 брендов / 132 запроса (v0.7.0)
│   ├── fixtures/                   # для offline-режима
│   ├── runtime/                    # БД, скачанные RKN-дампы, sessions
│   └── exports/                    # CSV/TXT экспорты
├── accounts/                       # tdata пула + proxies.txt (НЕ в git, .gitignore)
├── deploy/
│   ├── install.sh                  # bootstrap скрипт для прода
│   ├── nginx.conf.example
│   └── systemd/                    # 5 unit-файлов: web + ct/rkn/dns/(crawl/resolve на проде)
├── docs/
│   ├── architecture.md             # внутренности
│   └── roadmap.md                  # план + «Идеи»
├── README.md
├── AGENTS.md                       # ЭТОТ ФАЙЛ
└── pyproject.toml                  # deps + ruff/pytest config
```

## Dev-loop

```bash
# Setup (один раз)
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev,web]"

# Перед каждым коммитом
.venv/bin/python -m pytest -q              # 94 / 94 должно быть зелёным
.venv/bin/python -m ruff check tgambling tests

# Live web-UI (для проверки UI-правок локально)
WEB_USER=admin WEB_PASS=$(openssl rand -hex 16) WEB_SECRET=$(openssl rand -hex 32) \
  .venv/bin/tgambling web --port 8080
# → http://127.0.0.1:8080/login
```

## Тестовая дисциплина

- Все новые фичи покрываем тестом. Конвенция: для модуля `tgambling/X/Y.py`
  тест в `tests/test_Y.py` (или `tests/test_X_Y.py` если коллизия имён).
- Тесты должны быть **offline** — никаких реальных запросов в TG/crt.sh/RKN.
  Используем фикстуры (`tests/fixtures/...`), `MagicMock`, или
  `tgambling.discovery.fixtures.FixtureSource`.
- Auth тесты в `tests/test_web.py` — обязательны для любого нового
  endpoint'а (`test_auth_all_protected_routes` параметризует все защищённые
  роуты, при добавлении нового — допиши его туда).
- `pytest -k "<pattern>"` для быстрого прогона подмножества во время dev.

## Стайл

- Python 3.10+ syntax: `X | None` вместо `Optional[X]`, `list[str]` вместо
  `List[str]`. mypy не используется, но type hints — везде.
- Docstring'и **на русском**, кратко по делу (см. существующий код:
  `tgambling/accounts/loader.py` — пример).
- Логирование через `logging.getLogger(__name__)` — никаких `print()`.
- Импорты сверху файла, не внутри функций (PEP8).
- `ruff` — единственный линтер. Не правь конфиг под себя — если правило мешает,
  обсуди с юзером.

## CLI / основные команды

Все команды через единый entry-point `tgambling` (см. `pyproject.toml`
[project.scripts]).

| Команда                            | Что делает                                                              |
|------------------------------------|-------------------------------------------------------------------------|
| `tgambling init`                   | Создать SQLite-схему (идемпотентно)                                     |
| `tgambling crawl [--mode fixture]` | Один полный проход по всем seed'ам                                      |
| `tgambling accounts add/list/test` | Пул TG-аккаунтов                                                        |
| `tgambling ct-poll`                | crt.sh — новые SSL-сертификаты по бренд-keyword'ам                      |
| `tgambling rkn-check`              | Проверка наших доменов против реестра RKN                                |
| `tgambling rkn-mine`               | Аналитика всего РКН-корпуса → новые бренды + паттерны                   |
| `tgambling dns-check`              | Async-DNS-резолв всех доменов                                           |
| `tgambling resolve`                | Размотка коротких ссылок                                                |
| `tgambling lyzem-discover`         | Lyzem.com — публичный TG-search без API                                 |
| `tgambling export`                 | CSV/TXT-экспорт корпуса с фильтрами по source/RKN/period                |
| `tgambling channels`               | Сводка / добавление вручную / экспорт каналов                           |
| `tgambling domains`                | Топ доменов по упоминаниям                                              |
| `tgambling web`                    | FastAPI UI                                                              |

`--help` на каждой команде содержит подробности.

## Аккаунты и прокси (важно)

**Боевой crawl требует пул TG-аккаунтов с tdata и по одному закреплённому
прокси на аккаунт.**

- tdata-папки лежат в `accounts/accNN/tdata/` (опентел читает оттуда
  auth_key, api_id/hash, device-fingerprint).
- Сам репо в `.gitignore` исключает `accounts/`. tdata в git **не пушим**.
- Прокси: **static residential ISP** (Telegram банит за rotation). 1 IP = 1
  аккаунт. Не шарим IP между аккаунтами.
- На прод-сервере все аккаунты лежат в `/opt/tgambling/accounts/`. Если
  деплоишь новые — `scp` tar.gz, распакуй в нужное место, после чего
  `tgambling accounts add --name accNN --tdata ... --proxy ...`.
- Прокси проверяй ДО регистрации: `curl --socks5 user:pass@ip:port api.telegram.org`
  должен вернуть HTTP=302. Российские прокси массово блокируют MTProto
  (см. `docs/roadmap.md` → «Идеи»).
- При проблемах с opentele (`ValueError: not enough values to unpack`):
  это старый Telethon-session в `accounts/accNN/accNN.session` блокирует
  свежий конверт из tdata. Удали `accNN.session` и `accNN.session-journal`,
  опентел сгенерит новый из tdata.

## Production deploy

Прод на **193.247.81.217** (Ubuntu 24.04, 1 CPU, 891 MB RAM, 14 GB disk —
**впритык**).

- Код: `/opt/tgambling`
- БД: `/opt/tgambling/data/runtime/tgambling.db`
- Аккаунты: `/opt/tgambling/accounts/`
- venv: `/opt/tgambling/.venv`
- Конфиг: `/opt/tgambling/.env` (chmod 600, WEB_USER + WEB_PASS + WEB_SECRET +
  ACCOUNTS_ROOT + DB_PATH + SEEDS_PATH + …)
- Web-сервис: `tgambling-web.service`, биндится на `172.18.0.1:8090`
  (docker-bridge IP, доступен только nginx-контейнеру; снаружи 8090 закрыт).
- nginx: vhost `/root/tonoracul/nginx/conf.d/tgambling.conf`, certbot
  существующего проекта обновляет наш сертификат автоматически.
- Systemd-таймеры: `tgambling-crawl` (каждые 6ч), `-resolve` (каждые 3ч),
  `-ct` (2 раза/день), `-rkn` (раз в сутки), `-dns` (раз в 3 дня). Все с
  `MemoryMax`/`CPUQuota`-лимитами.

**Не делай на проде без согласия:**
- `systemctl restart` любых сервисов (могут уронить tonoracul).
- `docker prune` без флага `-f` и проверки (живые контейнеры рядом).
- `rm -rf` чего угодно.
- Перенастройка nginx (один общий контейнер с tonoracul, его конфиг шарится).

**Что можно делать спокойно:**
- Читать `journalctl -u tgambling-*` для отладки джоб.
- `tgambling accounts list/test` (read-only).
- `curl http://172.18.0.1:8090/api/*` (если ssh-ишься в сервер).
- `tar -czf` БД для бэкапа.

## PR-workflow

- PR создаём один раз (`gh pr create`), потом всё пушим в его branch.
  Текущий PR: https://github.com/wellskii/TGambling/pull/1, branch
  `devin/1778540967-initial-prototype`.
- Перед коммитом: `ruff check` + `pytest`. Без зелёных тестов не пушим.
- Сообщения коммитов в стиле:
  ```
  v0.X.Y: <короткая суть>

  - тире-список основных изменений
  - тире-список основных изменений
  ```
- Описание PR обновляется через `gh pr edit --body` или `git_pr update`,
  когда добавляется новая версия.

## Куда смотреть, когда что-то сломалось

| Симптом                                                | Где смотреть                                                 |
|--------------------------------------------------------|--------------------------------------------------------------|
| Веб-UI отдаёт 500                                       | `journalctl -u tgambling-web -n 50`                          |
| Crawl ничего не находит                                 | `tgambling accounts list` — есть ли active без cooldown      |
| `Failed to load account 'accNN': not enough values...`  | Удалить старый `accounts/accNN/accNN.session`                |
| Прокси не пропускает TG                                  | `curl --socks5 ... api.telegram.org` → ожидаем 302; на DC2 (149.154.167.50:443) — TCP-ACK без RST |
| `ConnectionError: Connection to Telegram failed 5 times` | Прокси либо мёртв, либо блокирует MTProto (см. выше)         |
| Тесты упали локально, но в CI зелёные                    | CI на репо НЕ настроен — `gh pr checks` всегда 0/0/0. Локальный pytest — единственный источник истины. |

## Чего НЕ делать

- Не запускать `tgambling crawl` без `--mode fixture` локально на dev-машине,
  если ты не уверен, что прокси/аккаунты не отравлены — может зажечь cooldown.
- Не пушить tdata, sessions, `.env`, `proxies.txt` в git.
- Не править `data/seed_brands.yml` ad-hoc — расширение seed'ов идёт через
  `tgambling rkn-mine` → ручной review → отдельный коммит.
- Не менять `accounts.status` массово SQL-апдейтами без логирования.
- Не убирать `WEB_AUTH` middleware с роутов «для удобства тестов» — auth
  тесты ловят такое.

## Контакт

- Юзер: Владимир (Telegram). Русскоязычный.
- Прод-домен: tg.agentsova.ru.
- Если нужны секреты (proxy creds, TG-аккаунты) — спроси, не выдумывай.
