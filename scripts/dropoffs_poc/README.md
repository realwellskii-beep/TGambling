# Drop-recon PoC (v0.8.0)

Прототип сбора реквизитов дропов (телефоны/карты/СБП) с alive-сайтов казино.

**Статус:** PoC, не интегрирован в основной pipeline `tgambling`. Все скрипты — standalone и должны вызываться напрямую из `.venv`.

## Файлы

| Файл | Назначение |
|---|---|
| `recon_casher35.py` | Полный pipeline для casher35.win: регистрация → капча (OpenCV+rucaptcha fallback) → IMAP-подтверждение → касса → перебор методов. ~1000 строк. CLI-флаги: `--manual-captcha`, `--max-attempts`. |
| `register_via_cdp.py` | Lightweight-вариант: подключается Playwright'ом к уже запущенному Chrome через CDP (`http://localhost:29229`), что позволяет человеку видеть форму и **руками** протащить слайдер капчи. После успеха сохраняет `storage_state()` → `auth_state_latest.json`. |
| `captcha_solver.py` | OpenCV template-match для слайдер-капчи (4 метода: TM_CCOEFF_NORMED + edge-detect + multi-scale + sub-pixel). Confidence до 0.93 на тестовых картинках. |
| `rucaptcha_client.py` | Обёртка над rucaptcha.com `coordinates` API. Кидаем bg-JPEG + piece-PNG, через 20-30с получаем x-координату дырки. Ключ хранится в env `RUCAPTCHA_API_KEY` (org-scope). |
| `email_verifier.py` | IMAP-полл rambler.ru. Из 40 аккаунтов в `.secrets/emails.txt` живы 16 (остальные либо просрочены, либо IMAP отключён). |
| `proxies_ru.txt` | 10 RU-IP без auth (анонимизированный sample). Полный список с creds лежит на проде в `accounts/proxies.txt` (не для git). |
| `.secrets/emails.txt` | 40 rambler-почт (chmod 600, в `.gitignore`). |

## Ключевые находки PoC

1. **casher35.win** защищён **PerimeterX** (`server: PWS/8.3.1.0.8`) + кастомным Geetest-вариантом от GravityGroup (`go-captcha gc-wrapper`).
2. **OpenCV-солвер** даёт confidence 0.93 — координаты правильные.
3. **rucaptcha** даёт правильные координаты за 20-30с (баланс $300).
4. **Но** Geetest-вариант режет 5/6 drag-ов на проверке humanness mouse-trail (даже после `playwright-stealth` + Bezier-кривой + jitter'ов). 1/6 проходит — значит не неразрешимо, просто стохастично.
5. **После ~30 попыток** с одного IP PerimeterX тихо роняет любую попытку открыть капчу-модалку (overlay появляется и сразу закрывается, картинки не грузятся). Не возвращает 429 — soft-ban.

## Что делать дальше

См. `docs/roadmap.md` → `v0.8 — Drop-recon (PoC)`. Краткая суть:
- **План B**: Из 153 alive выбрать сайты БЕЗ go-captcha/PerimeterX (HEAD + GET-проба), доказать pipeline там.
- **Drag-trail recorder**: записать реальную траекторию курсора с десктопа, реплеить с джиттером на каждой регистрации. Координаты — rucaptcha, trail — человек.

## Как запустить (после восстановления IP / переключения на простой сайт)

```bash
cd /home/ubuntu/TGambling
.venv/bin/python scripts/dropoffs_poc/recon_casher35.py --max-attempts 4
```

Результаты в `data/dropoffs/casher35/run_<timestamp>/`:
- `report.json` — структурированный отчёт
- `01_home.png`, `02_signup.png`, `03_state_after_solve.png`, `04_cashier.png` — скриншоты
- `auth_state.json` (+ `auth_state_latest.json` в parent dir) — сохранённые cookies/localStorage для reuse
