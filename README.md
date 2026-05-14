> ⚠️ **Вторичная ветка разработки**
>
> Основной репозиторий: https://github.com/wellskii/TGambling
> Этот репозиторий используется как вторичная копия для параллельной разработки (Devin / эксперименты).
> Источник правды: `wellskii/TGambling`.
# TGambling

> Detector of online-casino channels and their mirror domains in Telegram.

Прототип под задачу: найти в публичном Telegram каналы, которые продвигают онлайн-казино, и вытащить из них список доменов (включая зеркала) для последующей блокировки.

Текущий статус — **MVP / v0.1**. Архитектура заложена под пошаговое расширение (см. [`docs/roadmap.md`](docs/roadmap.md)).

## Что уже работает

- **Discovery** через глобальный поиск Telegram (Telethon, user-аккаунт): для каждого бренда из seed-файла находит публичные каналы.
- **Scrape** последних N сообщений каждого найденного канала.
- **URL extraction** — регулярки по http(s)-ссылкам и голым доменам, плюс `tldextract` для устойчивости к экзотическим TLD (`.bet`, `.casino`, `.top`, `.click`, `.xyz`, …).
- **Storage** — SQLite (один файл) с нормализованной схемой `channels / messages / extracted_urls / domains`.
- **CLI** — `tgambling crawl`, `tgambling channels`, `tgambling domains`.
- **Offline-режим** на фикстурах — pipeline можно гонять без TG-сессии (полезно для тестов и демонстраций).

## Чего пока нет (см. roadmap)

- TGStat / Lyzem как альтернативный/дополнительный источник (масштабнее, чем native-search).
- Certificate Transparency + reverse-search (домен→канал).
- Резолвинг shortlinks и редиректов, fingerprint лендинга (favicon hash, SSL SAN, operatorId).
- LLM-классификатор (DeepSeek / Sonnet) для каналов с шумом.
- Mirror clustering (DBSCAN по техническим признакам).
- Admin Web UI (Next.js) и оператор-бот (aiogram) для review.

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

Заполните минимум:

- `TG_API_ID`, `TG_API_HASH` — получите на <https://my.telegram.org> → API development tools.
- `TG_PHONE` — телефон user-аккаунта в формате `79991234567`.

При первом запуске Telethon запросит SMS-код подтверждения и сохранит сессию в `sessions/<TG_SESSION_NAME>.session` (этот файл — секрет, в git не попадает).

### 3. Запуск

**Оффлайн (на фикстурах, без TG):**

```bash
tgambling crawl --mode fixture
tgambling channels
tgambling domains
```

Должно вывести 2 канала из `data/fixtures/sample_messages.json` и 3 «казино-домена».

**Боевой режим:**

```bash
tgambling crawl --mode telethon
```

Пройдёт по всем `brand × query` из `data/seed_brands.yml`, найдёт публичные каналы, прочитает по `MESSAGES_PER_CHANNEL` (по умолчанию 200) последних сообщений из каждого, вытащит URL.

### 4. Посмотреть результат

```bash
tgambling channels                  # сводка по найденным каналам
tgambling domains --limit 100       # топ доменов по упоминаниям

sqlite3 data/runtime/tgambling.db   # любые произвольные SQL-запросы
```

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

