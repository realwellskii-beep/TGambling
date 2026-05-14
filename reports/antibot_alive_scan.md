# Antibot scan + кластеризация — отчёт по 152 alive-доменам

**Дата:** 2026-05-14
**Источник списка:** `data/exports/dns_status.csv` (filter: `dns_status=alive`)
**Инструмент:** `scripts/antibot_detect/cli.py --batch ... --cluster --no-deep --workers 12`
**Сырые данные:** `reports/clusters_alive152.json`

---

## TL;DR

- **152 alive домена ≈ 127 независимых backend'ов** (8 multi-domain кластеров).
- **65 доменов (43%) — без detected anti-bot защиты**. Это «free» цели: пайплайн plan-B заработает на них без любых усилий по обходу капчи.
- Ещё **48 доменов (32%) — только Cloudflare без активного Bot Manager** (`Server: cloudflare`, без `__cf_bm`/`cf-mitigated`). Эти тоже простые — Cloudflare там как DNS/edge, не как защита.
- **38 доменов (25%) — Cloudflare BM активен** (cookie `__cf_bm` ставится, score=100). Это уже challenge-сценарий, но Cloudflare BM в gambling-сегменте легче чем PerimeterX.
- **1 домен с PerimeterX** (nova-stair.com) — единственный «жёсткий» случай в этом корпусе.
- **DataDome — 0**.
- Главная находка: **VAVADA-кластер из 14 зеркал — это один backend**. Спалившись на одном — спалились на всех 14. Достаточно работать с одним.

## Стратегический вывод

Капча — не bottleneck для текущего корпуса. Из 152 alive доменов **80%+ можно
парсить без серьёзных усилий по антибот-обходу**. Drag-trail recorder / Kameleo /
mobile-proxy инфраструктура — НЕ нужна для большинства целей, она нужна только
для ~39 сложных сайтов.

Приоритеты пересматриваются так:

1. **Сначала закрыть 113 простых сайтов** (65 без защиты + 48 с weak Cloudflare).
   На них golden-path pipeline (registration → cashier → extraction) отполируется
   без каких-либо костылей.
2. После закрытия простых — заняться 38 Cloudflare-BM сайтов. Для них достаточно
   человеческого профиля браузера + `register_via_cdp.py` (одна ручная регистрация
   на каждого оператора, дальше автомат на сохранённых cookies).
3. PerimeterX-кейс (nova-stair.com) — отдельная задача, **не блокирует** основной
   pipeline. Делать в последнюю очередь либо вовсе пропустить.

## Распределение по защите

| Категория                                    | Кол-во | %    |
|----------------------------------------------|--------|------|
| Без detected защиты (no signals)             | 65     | 43%  |
| Cloudflare BM (weak — только `Server` header) | 48    | 32%  |
| Cloudflare BM (strong — `__cf_bm`/`cf-mitigated`) | 38 | 25%  |
| PerimeterX/HUMAN                             | 1      | <1%  |
| DataDome                                     | 0      | 0%   |
| **Итого**                                    | 152    | 100% |

## Распределение по ASN

| ASN                                  | Доменов |
|--------------------------------------|---------|
| AS13335 CLOUDFLARENET                | 104     |
| AS211072 MFI-AS (CY)                 | 14      |
| AS16509 AMAZON-02                    | 10      |
| AS209242 CLOUDFLARESPECTRUM          | 5       |
| AS202492 SGHL1-AS (SC)               | 4       |
| AS198610 BEGET-AS (RU)               | 3       |
| AS396982 GOOGLE-CLOUD-PLATFORM       | 2       |
| AS43350 NFORCE (NL)                  | 2       |
| AS46475 LIMESTONENETWORKS            | 2       |
| AS14061 DIGITALOCEAN-ASN             | 2       |

Cloudflare хостит две трети корпуса. Это объясняет, почему «Cloudflare BM weak»
встречается так часто — у большинства gambling-сайтов CF используется как DNS/edge,
без включения платного Bot Manager'а.

## Кластеры (multi-domain)

Ниже — 8 групп, где несколько доменов принадлежат одному backend'у. **Всего 33
домена сидят в multi-кластерах, остальные 119 — singleton'ы** (один домен = один
backend).

### 1. VAVADA mega-cluster — 14 доменов, shared_risk=high

```
kazinovavada5.ru                vavada-casino-reviews-bg.space   vavada84.com
vavada--zerkalo.xyz              vavada-casino7.site              vavadaofficial.xyz
vavada-10.ru                     vavada.center                    vavadaoriginal.online
vavada-4.ru                      vavada7com.site                  vavadas06.store
vavada-casino-kk.space           vavada-casino-lt.space
```

- **Rationale:** одинаковый `html_head_sha256` = e62a29dc6ed8cc24…
- **ASN:** AS13335 CLOUDFLARENET (все 14 на Cloudflare)
- **Title:** «VAVADA Online Casino | Вход»
- **Implication:** один и тот же фронт. Регистрация / cashier / extraction достаточно
  отладить на **одном** из 14. Если на одном словили rate-limit / captcha — все 14
  «горят» для этого IP/fingerprint.

### 2. 1wavd-кластер — 6 доменов, shared_risk=high

```
1wavd.top, 1wvls.top, 1wxml.top, hstores.com, mostbet--az.com, parimatch--official.com
```

- **Rationale:** одинаковый `html_head_sha256` = d0b5749fec932d81…
- **ASN mix:** AS13335 Cloudflare + AS16509 Amazon-02
- **Implication:** один templating-бэкэнд под разными брендами (1win, mostbet, parimatch).
  Сильное подозрение на partner/whitelabel-сетку.

### 3. legzoway / martinway / roxway — 3 домена, shared_risk=medium

```
legzoway61.com, martinway62.com, roxway51.com
```

- **Rationale:** одинаковый IP 45.85.118.7 (Cloudflare Spectrum)
- **Bot mgmt:** Cloudflare BM активен (score=100)
- **CF DC:** PDX
- **Title:** «Just a moment…» (CF challenge page)
- **Implication:** Cloudflare-фронт с включённым BM. Регистрировать на одном =
  трогать общий CF account.

### 4. bit.ly / mlbt.cc — 2 домена, shared_risk=high

```
bit.ly, mlbt.cc
```

- **Rationale:** одинаковый `favicon_sha256` = 4260c4ca799132f0…
- **ASN:** AS396982 GOOGLE-CLOUD-PLATFORM
- **Title:** «Bitly Connections Platform», «Custom Domain by Bitly»
- **Это не казино!** Bitly URL-shortener. Скорее всего попал в alive-corpus потому,
  что какие-то TG-каналы постят `bit.ly/...`-ссылки. **Filter out** на этапе
  url-extraction или после `resolve` step'а.

### 5. 1wnurc.com / sshmax.com — 2 домена, shared_risk=high

```
1wnurc.com, sshmax.com
```

- **Rationale:** одинаковый `html_head_sha256` = 57ba8f851b69a061…
- **ASN mix:** AS43350 NFORCE (NL) + AS46475 LIMESTONENETWORKS (US)

### 6. digital-rounds.top / digitals-smooths.top — 2 домена, medium

```
digital-rounds.top, digitals-smooths.top
```

- **Rationale:** одинаковый IP 46.173.25.228 (Beget RU)
- **No bot mgmt detected.** Один backend, мелкая «брендовая» сетка.

### 7. fonpromo.xyz / gonzo-clubs.com — 2 домена, medium

```
fonpromo.xyz, gonzo-clubs.com
```

- **Rationale:** одинаковый IP 188.166.38.100 (DigitalOcean)
- **No bot mgmt detected.** Один оператор с двумя брендами.

### 8. lkbb.cc / lkhq.cc — 2 домена, medium

```
lkbb.cc, lkhq.cc
```

- **Rationale:** одинаковый IP 194.67.193.140 (MFI-AS Cyprus)
- **Bot mgmt:** Cloudflare BM
- **CF DC:** PDX
- **Implication:** парные домены, скорее всего mirror'ы одного casino-проекта.

## Дополнительные находки

### Странные/подозрительные результаты

- **bit.ly попал в alive-corpus** (см. кластер #4) → нужен фильтр shortener-доменов
  в `tgambling/url_extractor.py` либо post-filter после `resolve` step'а. То же,
  вероятно, относится к `clck.ru`, `gra.ph` и другим shortener'ам — стоит
  пересмотреть seed/dropoff списки.
- **Singleton-кластеров 119** — это много. У реального оператора обычно >=3 зеркал.
  Это говорит о том, что либо (a) корпус сильно неполный (нашли только часть
  зеркал каждого бренда), либо (b) детектор пропускает реальные группировки
  потому что у этих сайтов разные TLS-серты + разные html_head (например, разные
  стартовые URL на одном WP-движке).
- Можно усилить группировку по **brand_hint** из `casino_domains.csv` (vavada/
  1win/1xbet/pin-up/mostbet/etc) — это уже семантический сигнал и его в техническом
  кластере нет.

### Recommendations

1. **Запустить плановый scrape на 113 простых сайтов** (no signals + weak CF).
   Это «free win» — никакой инфраструктуры по обходу не нужно.
2. **Добавить shortener-фильтр** в pipeline: bit.ly, clck.ru, gra.ph, ph.ze и т.п.
   удалять до того как они окажутся в alive corpus.
3. **Для VAVADA-кластера** (14 mirror'ов) — выбрать один (например, vavada.center)
   и работать только с ним. Сэкономим 13× попыток.
4. **PerimeterX-кейс nova-stair.com** — отдельная задача, можно отложить или
   вовсе пропустить.
5. Стоит расширить детектор: добавить **brand-similarity grouping** (по
   `brand_hint` из существующего корпуса) для случаев, где техника группировку
   не находит.

## Воспроизведение

```bash
# из корня репо
awk -F, 'NR>1 && $2=="alive" {print "https://"$1}' \
  data/exports/dns_status.csv > /tmp/alive.txt

source .venv/bin/activate
python scripts/antibot_detect/cli.py \
  --batch /tmp/alive.txt --cluster --workers 12 \
  --out reports/clusters_alive152.json

# summary
jq '.summary' reports/clusters_alive152.json
jq '[.clusters[] | select(.domain_count>=2) | {id: .cluster_id, n: .domain_count, risk: .shared_risk, rationale, domains: (.domains|.[0:5])}]' \
  reports/clusters_alive152.json
```
