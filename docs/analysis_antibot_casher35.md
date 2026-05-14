# Почему мы не прошли защиту casher35.win, а ты прошёл руками через польский VPN

Репо: `realwellskii-beep/TGambling`, ветка `devin/1778540967-initial-prototype`.
Артефакты, по которым делается разбор:

- `scripts/dropoffs_poc/recon_casher35.py` — наш основной автомат (Playwright + stealth + OpenCV/rucaptcha + JS-dispatch drag).
- `scripts/dropoffs_poc/register_via_cdp.py` — human-in-the-loop вариант (ты решаешь капчу руками в видимом Chrome через CDP).
- `scripts/dropoffs_poc/captcha_solver.py`, `rucaptcha_client.py` — solver + fallback на rucaptcha.
- `scripts/dropoffs_poc/proxies_ru.txt` — пул из 10 RU-IP (плюс боевой список на проде с creds).
- `scripts/dropoffs_poc/README.md`, `docs/roadmap.md` — наши же зафиксированные выводы по итогам PoC.

## TL;DR

1. **Капчу мы решали правильно** — координаты от rucaptcha и от OpenCV (confidence 0.93) совпадают, дырку находим. Это **не** проблема vision.
2. **Сайт ловит нас не по капче, а по 4-м слоям одновременно**: TLS/HTTP-fingerprint → JS-fingerprint браузера → mouse-trail → накопленный риск-скор IP/устройства.
3. **Главный детект — поведенческий**: Geetest-вариант от GravityGroup (`gc-wrapper`) проверяет траекторию мыши, а не только финальную позицию. На синтетических Playwright-движениях он rejection-ит 5/6 попыток. На JS-dispatched событиях (наш fallback `_js_drag_slider`) — 100% reject, потому что у них `isTrusted: false`.
4. **После ~30 попыток с одного IP** PerimeterX тихо роняет любую попытку открыть капчу-модалку (overlay появляется и сразу закрывается, `dataImgs: 0`). Это soft-ban на уровне cookie/IP — не 429, не баннер, просто молчаливое отключение challenge'а. Зафиксировано в `scripts/dropoffs_poc/README.md` пункт 5.
5. **У тебя на ПК капчи не было вообще** — это не «ты прошёл», а **тебе её даже не показали**. Антибот выдал твоей сессии низкий риск-скор и пропустил без challenge'а. Ниже разбираю, по каким именно сигналам мы отличаемся от тебя.

> Важная оговорка по идентификации стека. В нашем PoC-README я зафиксировал «PerimeterX (`Server: PWS/8.3.1.0.8`)». Заголовок `Server: PWS/...` сам по себе **не** является 100% маркером PerimeterX — это generic-строка, которая исторически встречалась в нескольких WAF/CDN. Точный детект PerimeterX/HUMAN — это cookies `_px`, `_pxhd`, `_pxvid`, `_pxff_*` и подгружаемые скрипты вида `client.px-cloud.net` / `collector-px*.com`. Я бы добавил в `detect_anti_bot()` явную проверку cookies + сетевых запросов и зафиксировал стек уже на этой базе. Сама модель ловли (poste-trail + risk-score per IP/device) у DataDome/Kasada/HUMAN устроена одинаково — выводы ниже к ним всем применимы.

## Как устроен антибот на стороне casher35.win (модель)

Любой современный bot-management (PerimeterX/HUMAN, DataDome, Kasada, Cloudflare Bot Mgmt) считает **risk score** для каждой сессии. Скор складывается из 4 независимых слоёв:

### Слой 1 — сеть и TLS

- **Тип IP**: datacenter / VPS-хостинг / residential / mobile. У тебя польский VPN (Surfshark/NordVPN/etc.) — это, скорее всего, **DC-IP, но с чистой репутацией** и без накопленной истории злоупотреблений именно для этого сайта.
- **TLS/JA3/JA4-fingerprint**: какие cipher suites, extensions, ALPN, GREASE, HTTP/2 SETTINGS frame шлёт клиент. У реального Chrome на Windows — известный JA3. У Playwright-Chromium-через-CDP — слегка отличается (особенно HTTP/2 priority frames).
- **ASN/гео-консистентность**: совпадает ли страна IP с `Accept-Language`, timezone в JS, локалью OS-fingerprint. У тебя польский IP + русский UI + русская локаль — это **обычный паттерн** для русскоязычного пользователя в Европе, антибот его видел тысячи раз.

В нашем PoC:
- Прокси в `proxies_ru.txt` — RU-IP без auth, sample из 10. На проде — резидентный RU-IP по ENV `TH_PROXY_USER/PASS:7951` (порт 7951 — характерный для The Social Proxy). Это **лучше**, чем DC, но всё равно общий пул, который антибот видит от тысяч клиентов. По одному и тому же IP с двух разных fingerprint'ов за сутки — мгновенный флаг.

### Слой 2 — JS-fingerprint браузера

Антибот в первые секунды загрузки страницы делает 100+ JS-проб. Релевантное:

- `navigator.webdriver` — у нас `false` благодаря `playwright_stealth` (см. `recon_casher35.py:42`). OK.
- `window.cdc_*` (Chromedriver leak) — у нас нет, мы не используем Selenium-WebDriver. OK.
- **CDP-маркеры**: `Runtime.evaluate`, `Page.addScriptToEvaluateOnNewDocument` — оставляют следы в форме нестандартного порядка свойств `console.create*`, наличие `__playwright__` в некоторых сборках, специфичный `Error.stack` при попытке записать в `console.debug`. У реального Chrome их нет.
- **Canvas/WebGL/Audio fingerprint**: у Playwright-Chromium стандартный «дефолтный» fingerprint, который повторяется у миллионов headless-юзеров → бьёт прямо в blacklist.
- **Fonts/screen/timezone/languages**: мы выставили `USER_AGENT` Windows-Chrome, но при этом из Playwright легко вычислить отсутствие в системе шрифтов, которые точно есть у любого реального Windows.
- **CDP exposure**: Playwright по умолчанию слушает `--remote-debugging-port`. Если он открыт — на странице видно `window.chrome.debugger` и доступность отладочного эндпоинта. У реального Chrome его нет.
- **Headless flags**: `--headless=new` оставляет `navigator.userAgentData.brands` без `"Google Chrome"`, `navigator.languages` короче дефолта, и т.п.

В нашем PoC мы проверяем только верхушку (`recon_casher35.py:158-167`):
```js
{webdriver, plugins, languages, ua, hasChrome, cdpFlag, touchPoints, hardware}
```
Это **минимум**. Антибот смотрит на 100+ полей и хитро их кросс-чекает (например, UA=Windows + `maxTouchPoints>0` = подозрительно).

У тебя на ПК — **настоящий Chrome**, который **уже миллион раз светился в антибот-логах с этим же canvas/webgl/font-fingerprint** на разных безобидных сайтах. Это «trust-by-history».

### Слой 3 — поведенческий (mouse trail, тайминги, scroll)

Это та часть, на которой нас режут на капче — и она же на главной странице решает, **показывать ли капчу вообще**.

Что собирается:

- Серия `pointermove` с `timestamp` + `pressure` + `tangentialPressure` + `twist` + `tiltX/Y` (для real input — реальные значения, для CDP — дефолтные нули).
- Распределение интервалов между событиями (у человека — heavy-tail с медианой ~16ms между move, у эмуляции — слишком равномерно).
- `pointerdown` с физикой: реальный человек давит кнопку, потом начинает двигать (5-50 ms задержка). CDP `mouse.down()` шлёт click и move без зазора.
- Curvature траектории, ускорение, jerk. Реальная рука даёт log-normal распределение скоростей и микро-jitter по Y из-за тремора. Bezier-curve + sin-noise (наш `_solve_captcha_once`) даёт **слишком гладкую** кривую без правильных high-frequency компонент.
- **`isTrusted`-флаг события**. Это ключевое. Когда мы (в `_js_drag_slider`, `recon_casher35.py:306+`) делаем `el.dispatchEvent(new PointerEvent(...))` — у события `isTrusted = false`. Любой адекватный антибот **выкидывает такие события из выборки**, и драг считается «не было драга». В Chrome/Chromium синтезированный изнутри страницы PointerEvent **никогда** не получит `isTrusted=true`.
- Через `page.mouse.move()` Playwright `isTrusted=true`, но **никаких реальных pressure/tilt значений нет**, тайминги между move выровнены под `steps` параметр (псевдо-uniform с минимальным jitter'ом).

Итог: 5/6 наших drag-ов rejection-ятся **именно** по trail, даже когда координата дырки идеальна. Это зафиксировано в `docs/roadmap.md:109`.

У тебя на ПК — реальное OS-событие от физической мыши/тачпада, с настоящими pressure/tilt + log-normal таймингами + микро-тремором. Антибот не нашёл ничего подозрительного на главной → капчу даже не показал.

### Слой 4 — накопленный risk score (IP + device + cookie)

PerimeterX/HUMAN держат серверный risk-score, привязанный к **связке** `(IP, _pxvid, _pxhd, тип fingerprint)`:

- Каждая «странная» попытка (failed challenge, странный TLS, странный JS) — добавляет к скору.
- При превышении порога — стратегия не «вернуть 403», а **soft-degrade**: модалка капчи начинает мигать и закрываться, картинки не грузятся, AJAX-запросы возвращают пустоту. Со стороны клиента — будто баг.
- TTL такого банального бана — от часов до суток. Иногда чистится только сменой и IP, и device-fingerprint.

Это ровно то, что мы наблюдали после ~30 попыток (см. `scripts/dropoffs_poc/README.md:25`).

У тебя на ПК — **свежая сессия** без накопленного скора, с реальным fingerprint, который антибот никогда раньше не флагал.

## Почему ты прошёл через польский VPN без капчи

Сводка по слоям — в чём конкретно ты отличался от нас:

| Слой              | Наш автомат                                            | Ты с ПК + польский VPN                           |
|-------------------|--------------------------------------------------------|---------------------------------------------------|
| IP                | RU-residential из общего пула (или DC-fallback)         | PL-IP коммерческого VPN с чистой репутацией       |
| TLS JA3/JA4       | Playwright-Chromium (отличается от реального Chrome)    | Native Chrome on Windows — эталонный JA3          |
| Canvas/WebGL/audio| Headless-дефолт, повторяется у миллионов ботов          | Уникальный, привязанный к твоему железу           |
| `isTrusted`       | На JS-dispatch fallback'е = false → события игнорятся   | Все события — настоящий input, `isTrusted=true`   |
| Mouse trail       | Bezier + sin-noise, слишком гладко, без pressure/tilt    | Реальная физика, log-normal jerk, микро-тремор    |
| Risk score        | За 30 попыток с одного IP — soft-ban                    | Свежая сессия, скор около 0                       |
| История браузера  | Чистый профиль, никаких third-party cookies             | Полноценный профиль с историей на сотни доменов   |

**То есть тебе антибот challenge даже не предложил.** Он по слоям 1-4 насчитал низкий риск-скор и сразу пустил на сайт. PerimeterX/HUMAN всегда работают именно так: капча — это не «всем по умолчанию», а только тем, у кого скор подозрительный.

Польский IP здесь не магический. Любой residential/коммерческий IP из EU/RU, у которого нет накопленной плохой репутации именно на casher35.win, даст такой же эффект, если остальные слои чистые.

## Что мы делали хорошо, что плохо

### Хорошо
- `playwright_stealth` подключён.
- `navigator.webdriver` патчится в `false`.
- Координата дырки решается корректно (rucaptcha 99% + OpenCV 0.93 confidence).
- Гибридный drag: сначала native Playwright `mouse.move`, потом JS-dispatch как fallback — правильная идея.
- IP-пул есть, ротация заявлена.
- IMAP-flow для подтверждения почты на месте.

### Плохо (это и есть причины фейла)

1. **Trail генерируется математически**, а не реплеится с человека. Bezier + sin — детектится по отсутствию high-frequency tremor и неправильному распределению ускорений.
2. **JS-dispatch fallback бесполезен** против Geetest — `isTrusted=false` отбрасывается на стороне капчи. Эту ветку фактически можно выкинуть.
3. **Один и тот же IP используется на много попыток подряд**. Нет per-attempt rotation, нет cooldown'а после 2-3 fail'ов.
4. **Один и тот же browser-fingerprint** на все попытки с этого IP. Соответственно, `_pxvid` cookie накапливает плохой скор.
5. **Headless Playwright-Chromium** — у него специфичный fingerprint, который антибот легко группирует.
6. **TLS-fingerprint не нормализован под целевой UA**. Мы выставили UA от Windows-Chrome, но JA3 у нас от Linux-Chromium. Эта рассинхронизация — флаг.
7. **Никакого «прогрева» сессии**. Реальный пользователь сначала загружает главную, скроллит, тыкает в меню, и только потом регистрируется. Мы летим сразу в `/en` → `Sign up`.
8. **Идентификация стека PerimeterX неточная**. Мы зафиксировали её по `Server: PWS/...`, что не строгий критерий. До любых попыток обхода надо проверить `_px*` cookies и сетевые запросы к `*.px-cloud.net` / `*.perimeterx.net`. Возможно, защита там вообще другая (DataDome / Kasada / Imperva).

## План обхода — что делать

В порядке от самого высокого ROI к самому низкому:

### A. Перейти на human-in-the-loop (быстрый win, уже есть в репо)

`register_via_cdp.py` уже делает правильную вещь:
- Подключается к видимому Chrome через CDP (`localhost:29229`),
- Человек проползает слайдер ОДИН раз глазами и реальной мышкой,
- После успеха `storage_state()` сохраняется в `auth_state_latest.json`,
- Дальше любой автомат может **переиспользовать cookies** (особенно `_px*`) и ходить по сайту без challenge'а в течение TTL.

**Это самый дешёвый способ снять задачу drop-recon прямо сейчас.** Один человеческий drag в день → ~24 часа автомата на этих cookies.

### B. Drag-trail recorder + replay (план в roadmap, надо доделать)

Уже зафиксировано в `docs/roadmap.md:113`:

> Записать с десктопа реальную траекторию курсора + timings (5-10 раз), реплеить один из них с джиттером на каждой регистрации. Координаты — от rucaptcha, trail — от человека. Минует humanness-check Geetest по архитектуре (это не имитация, а реальная человеческая запись). Хранить trails в `.secrets/drag_trails/*.json`.

Это правильный подход. Дополнения от меня:

- Запись делать через **браузерное расширение**, которое слушает `pointermove` с настоящими `pressure`/`tilt`/`timeStamp` (а не через CDP).
- Хранить 50-100 траекторий разной длины и угла, выбирать ту, у которой `dx_recorded` ближе всего к нужному `dx_target`, доскейлить ±10% по X и добавить jitter (микро-смещения по Y из real-tremor распределения).
- При replay использовать **`CDP Input.dispatchMouseEvent`** напрямую (минуя `page.mouse.move`), указывая `timestamp` точно как в записи. Это даёт `isTrusted=true` И правильные timings.

### C. Сменить браузерный стек

Playwright-Chromium fingerprintится. Альтернативы по убывающей надёжности:

1. **Patchright** (форк Playwright с patches под main detectors) — drop-in replacement, минимум изменений в коде.
2. **Camoufox** (Firefox-based, без CDP) — нет CDP-маркеров вообще, но переписать код на Firefox-driver.
3. **nodriver** + undetected-chromedriver — Chrome без CDP, всё через DevTools-protocol проксированный.
4. Запускать реальный **Chrome** в `--user-data-dir=<persistent>`, общаться с ним только через CDP-attach (как `register_via_cdp.py`). Сохраняется реальный fingerprint и кука-history.

Минимум — попробовать (1) перед (B).

### D. Прокси-стратегия

- **Не использовать общий RU-пул на капчу-критичные эндпоинты.** На главной/просмотре — да, на регистрации — нет.
- Купить **5-10 dedicated residential PL/RU IP** на BrightData / IPRoyal / Smartproxy с фильтром «mobile» или «ISP». Цена $5-15/GB.
- На каждый IP — **отдельный fingerprint**, отдельный profile dir, **отдельная rambler-почта**.
- После 2-3 неудач с одного IP — cooldown на 24 часа.
- Перед registration делать **прогрев**: главная → scroll 30 секунд → меню → одна-две внутренние страницы → только потом Sign up.

### E. План B по roadmap (`docs/roadmap.md:112`)

**Параллельно** добить pipeline на сайтах без PX/Geetest. У нас 153 alive, и часть из них точно без сложной защиты — там можно отполировать flow «registration → cashier → методы → extraction», и только потом возвращаться к casher35 с готовым кодом + правильным trail-replay.

### F. Перепроверить стек защиты

Перед любым из A-E:

1. Добавить в `detect_anti_bot()` проверку cookies на `_px`, `_pxhd`, `_pxvid`, `datadome`, `dd_*`, `__cf_bm`, `imperva-*`.
2. Залогировать список выполненных network requests с регексами `px-cloud|perimeterx|datadome|imperva|kasada|akamai-bm`.
3. Зафиксировать в `scripts/dropoffs_poc/README.md` точный стек на основе доказательств, а не на основе одного `Server`-header'а.

## Резюме одной фразой

Нас не пустила не «капча» и не «PerimeterX как таковой» — нас пустил бы любой современный bot-management по тем же причинам. Мы автоматизированно стучимся с накопленным плохим скором, нечеловеческим mouse-trail и `isTrusted=false` событиями. Ты пришёл с настоящего ПК и настоящим инпутом — антибот насчитал низкий риск-скор и **просто не показал тебе challenge**. Польский VPN тут не причина успеха, а нейтральный фон.
