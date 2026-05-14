"""PoC v0.8.0 «Drop-recon»: автоматическая регистрация на casher35.win,
обход slider-капчи и сбор реквизитов из кассы.

Этапы (любой можно прогнать в отдельности через --phase):
1. open     — главная casher35.win/en, скриншот, anti-bot диагностика
2. register — открыть «Sign up», заполнить email/password, решить slider
3. verify   — IMAP-опрос rambler.ru, забрать письмо, кликнуть ссылку
4. cashier  — войти/проверить и открыть «Пополнить»
5. methods  — перебрать все методы оплаты, скриншот + extract

`--phase all` (по умолчанию) — весь pipeline до конца.

Использование:
    .venv/bin/python scripts/dropoffs_poc/recon_casher35.py \\
        --sessions 3 --headless --phase all
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import random
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from playwright.async_api import (
    BrowserContext,
    Page,
    Playwright,
    async_playwright,
)
from playwright.async_api import (
    TimeoutError as PWTimeout,
)
from playwright_stealth import StealthConfig, stealth_async

sys.path.insert(0, str(Path(__file__).resolve().parent))
from captcha_solver import solve_slider, to_dom_dx  # noqa: E402
from email_verifier import wait_for_verification  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("recon_casher35")

REPO_ROOT = Path(__file__).resolve().parents[2]
OUT_ROOT = REPO_ROOT / "data" / "dropoffs" / "casher35"
SECRETS_DIR = Path(__file__).with_name(".secrets")
# Сначала emails_working.txt (отфильтрованный список с рабочим IMAP),
# fallback — emails.txt (полный сырой список из пентеста).
EMAILS_FILE = SECRETS_DIR / "emails_working.txt"
if not EMAILS_FILE.exists():
    EMAILS_FILE = SECRETS_DIR / "emails.txt"
# Креды резидентного RU-прокси (заполняются из ENV / .secrets, не для git).
# Ожидаемые ENV-переменные: TH_PROXY_USER, TH_PROXY_PASS, TH_PROXY_PORT (default 7951).
PROXY_USER = os.getenv("TH_PROXY_USER", "")
PROXY_PASS = os.getenv("TH_PROXY_PASS", "")
PROXY_PORT_HTTP = int(os.getenv("TH_PROXY_PORT", "7951"))

PHONE_RE = re.compile(r"\+?\d[\d\s\-\(\)]{8,17}\d")
CARD_RE = re.compile(r"(?:\d{4}[\s\-]?){3}\d{4}")
WALLET_RE = re.compile(r"\b[A-Za-z0-9]{26,62}\b")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36"
)


@dataclass
class PaymentMethodSnapshot:
    method_label: str
    extracted_phones: list[str] = field(default_factory=list)
    extracted_cards: list[str] = field(default_factory=list)
    extracted_wallets: list[str] = field(default_factory=list)
    bank_name: str | None = None
    recipient_name: str | None = None
    amount_locked: str | None = None
    modal_text: str = ""
    screenshot_path: str | None = None
    error: str | None = None


@dataclass
class CaptchaAttempt:
    attempt: int
    dx_natural: int
    dx_dom: int
    confidence: float
    method: str
    succeeded: bool
    debug_path: str | None = None


@dataclass
class SessionReport:
    ip: str
    email: str | None = None
    started_at: float = 0.0
    finished_at: float | None = None
    phase: str = "?"
    home_screenshot: str | None = None
    signup_screenshot: str | None = None
    cashier_screenshot: str | None = None
    captcha_attempts: list[CaptchaAttempt] = field(default_factory=list)
    registered: bool = False
    verified: bool = False
    verification_link: str | None = None
    methods_listed: list[str] = field(default_factory=list)
    methods: list[PaymentMethodSnapshot] = field(default_factory=list)
    detected_anti_bot: list[str] = field(default_factory=list)
    fatal_error: str | None = None
    notes: list[str] = field(default_factory=list)


def load_proxies() -> list[str]:
    path = Path(__file__).with_name("proxies_ru.txt")
    return [ln.strip() for ln in path.read_text().splitlines() if ln.strip()]


def load_emails() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for ln in EMAILS_FILE.read_text().splitlines():
        ln = ln.strip()
        if not ln or ";" not in ln:
            continue
        em, pwd = ln.split(";", 1)
        out.append((em.strip(), pwd.strip()))
    return out


async def human_delay(low: float = 0.6, high: float = 1.8) -> None:
    await asyncio.sleep(random.uniform(low, high))


async def mouse_jitter(page: Page) -> None:
    try:
        for _ in range(random.randint(2, 4)):
            x = random.randint(200, 1100)
            y = random.randint(150, 600)
            await page.mouse.move(x, y, steps=random.randint(8, 20))
            await asyncio.sleep(random.uniform(0.1, 0.35))
    except Exception:  # noqa: BLE001
        pass


async def detect_anti_bot(page: Page, report: SessionReport) -> None:
    try:
        result = await page.evaluate(
            """() => ({
                webdriver: navigator.webdriver,
                plugins: navigator.plugins ? navigator.plugins.length : null,
                languages: navigator.languages,
                ua: navigator.userAgent,
                hasChrome: typeof window.chrome !== 'undefined',
                cdpFlag: !!window.cdc_adoQpoasnfa76pfcZLmcfl_Array,
                touchPoints: navigator.maxTouchPoints,
                hardware: navigator.hardwareConcurrency,
            })"""
        )
        logger.info("anti-bot env: %s", json.dumps(result, ensure_ascii=False))
        report.notes.append("env=" + json.dumps(result, ensure_ascii=False))
    except Exception as e:  # noqa: BLE001
        logger.warning("detect_anti_bot eval failed: %s", e)

    try:
        body_text = await page.evaluate("() => document.body.innerText || ''")
        markers = [
            "captcha",
            "cloudflare",
            "challenge",
            "Just a moment",
            "Проверка браузера",
            "checking your browser",
        ]
        for m in markers:
            if m.lower() in body_text.lower():
                report.detected_anti_bot.append(f"text:{m}")
    except Exception:  # noqa: BLE001
        pass


async def take_full_screenshot(page: Page, out: Path) -> str:
    out.parent.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(out), full_page=True)
    logger.info("screenshot saved -> %s", out)
    try:
        return str(out.relative_to(REPO_ROOT))
    except ValueError:
        return str(out)


def extract_payment_data(snap: PaymentMethodSnapshot, text: str) -> None:
    snap.modal_text = text[:5000]
    for m in PHONE_RE.finditer(text):
        candidate = re.sub(r"[\s\-\(\)]", "", m.group())
        if (10 <= len(candidate) <= 13 and candidate.isdigit()) or candidate.startswith("+"):
            snap.extracted_phones.append(m.group())
    for m in CARD_RE.finditer(text):
        snap.extracted_cards.append(m.group())
    for line in text.splitlines():
        low = line.lower()
        if "получател" in low and not snap.recipient_name:
            snap.recipient_name = line.strip()
        if "банк" in low and not snap.bank_name:
            snap.bank_name = line.strip()
        if ("ровно" in low or "сумма" in low) and not snap.amount_locked:
            snap.amount_locked = line.strip()


# ---------- captcha handling ----------


async def _grab_captcha_images(page: Page) -> tuple[str, str, dict] | None:
    """Найти на странице background-jpeg + piece-png, вернуть data-URL + rects.

    canvas-трюк даёт свежие пиксели (CSS-resize не влияет на naturalWidth).
    """
    info = await page.evaluate(
        """() => {
            const imgs = Array.from(document.querySelectorAll('img'));
            let bg = null, piece = null;
            for (const img of imgs) {
                if (!img.src) continue;
                if (img.src.startsWith('data:image/jpeg') && !bg) bg = img;
                if (img.src.startsWith('data:image/png') && img.src.length > 800 && !piece) piece = img;
            }
            if (!bg || !piece) return null;
            const toDataUrl = (img) => {
                const c = document.createElement('canvas');
                c.width = img.naturalWidth; c.height = img.naturalHeight;
                const ctx = c.getContext('2d');
                ctx.drawImage(img, 0, 0);
                return c.toDataURL('image/png');
            };
            const bgR = bg.getBoundingClientRect();
            const pcR = piece.getBoundingClientRect();
            return {
                bg_data_url: toDataUrl(bg),
                piece_data_url: toDataUrl(piece),
                bg_natural: {w: bg.naturalWidth, h: bg.naturalHeight},
                piece_natural: {w: piece.naturalWidth, h: piece.naturalHeight},
                bg_rect: {x: bgR.x, y: bgR.y, width: bgR.width, height: bgR.height,
                          top: bgR.top, bottom: bgR.bottom, left: bgR.left, right: bgR.right},
                piece_rect: {x: pcR.x, y: pcR.y, width: pcR.width, height: pcR.height,
                             top: pcR.top, bottom: pcR.bottom, left: pcR.left, right: pcR.right},
            };
        }"""
    )
    if not info:
        return None
    return info["bg_data_url"], info["piece_data_url"], info


async def _find_slider_handle_box(page: Page, bg_rect: dict) -> dict | None:
    """Найти box ползунка. Ищем SVG-содержащий элемент под bg, самый левый."""
    box = await page.evaluate(
        """(bgR) => {
            // расширяем поиск: всё что выглядит как draggable-кнопка под bg
            const candidates = [];
            const sliderBand = bgR.bottom + 100;
            const all = Array.from(document.querySelectorAll('div, button, span, svg'));
            for (const el of all) {
                const r = el.getBoundingClientRect();
                if (r.width < 15 || r.width > 100) continue;
                if (r.height < 15 || r.height > 80) continue;
                if (r.top < bgR.bottom - 10) continue;
                if (r.top > sliderBand) continue;
                if (r.left < bgR.left - 30) continue;
                if (r.left > bgR.left + bgR.width) continue;
                const cs = getComputedStyle(el);
                const isInteractive =
                    cs.cursor === 'pointer' || cs.cursor === 'grab' ||
                    cs.cursor === 'move' || cs.cursor === 'col-resize' ||
                    el.tagName === 'BUTTON' ||
                    el.querySelector('svg') !== null;
                if (!isInteractive) continue;
                candidates.push({
                    tag: el.tagName, cls: el.className && el.className.toString && el.className.toString().slice(0,80),
                    x: r.x, y: r.y, w: r.width, h: r.height,
                    cursor: cs.cursor, hasSvg: !!el.querySelector('svg'),
                });
            }
            // самый левый — это обычно и есть начальная позиция handle
            candidates.sort((a, b) => a.x - b.x);
            return candidates;
        }""",
        bg_rect,
    )
    if not box:
        return None
    logger.info("slider handle candidates (%d):", len(box))
    for c in box[:6]:
        logger.info("  %s", c)
    return box[0]


async def _js_drag_slider(
    page: Page,
    start_x: float,
    start_y: float,
    dx: float,
    *,
    n_steps: int = 42,
    overshoot: int = 8,
) -> None:
    """Драг через прямой dispatch pointer/mouse events на элемент gc-drag-block.

    Geetest-вариант (gc-drag-block) слушает pointer-события на самом handle,
    а не на window. Playwright mouse.* посылает события через CDP в window,
    что иногда не доходит до листенера элемента. Решение: dispatch raw events
    напрямую на найденный элемент.
    """
    end_x = start_x + dx
    peak_x = end_x + overshoot
    # Готовим JS-сценарий: находим элемент под (start_x, start_y) и шлём в него
    # pointerdown, серию pointermove с ease-in-out, pointerup.
    script = """
    async ({startX, startY, endX, peakX, steps, correction}) => {
        const elAt = (x, y) => {
            const el = document.elementFromPoint(x, y);
            if (!el) return null;
            // Поднимаемся до gc-drag-block / draggable
            let cur = el;
            while (cur && cur !== document.body) {
                const cls = (cur.className || '').toString();
                if (cls.includes('gc-drag-block') || cls.includes('slider-handle')) return cur;
                cur = cur.parentElement;
            }
            return el;
        };
        const handle = elAt(startX, startY);
        if (!handle) return {ok: false, reason: 'no handle element'};
        const handleClass = (handle.className || '').toString();

        const fire = (target, type, x, y) => {
            const opts = {
                bubbles: true, cancelable: true,
                clientX: x, clientY: y, screenX: x, screenY: y,
                button: 0, buttons: type === 'pointerup' || type === 'mouseup' ? 0 : 1,
                pointerId: 1, pointerType: 'mouse', isPrimary: true,
                pressure: type === 'pointerup' || type === 'mouseup' ? 0 : 0.5,
                view: window,
            };
            let evt;
            if (type.startsWith('pointer')) evt = new PointerEvent(type, opts);
            else if (type.startsWith('mouse')) evt = new MouseEvent(type, opts);
            else evt = new Event(type, opts);
            target.dispatchEvent(evt);
        };

        // Начинаем
        fire(handle, 'pointerover', startX, startY);
        fire(handle, 'pointerenter', startX, startY);
        fire(handle, 'mouseover', startX, startY);
        fire(handle, 'mouseenter', startX, startY);
        await new Promise(r => setTimeout(r, 30 + Math.random()*60));
        fire(handle, 'pointerdown', startX, startY);
        fire(handle, 'mousedown', startX, startY);
        await new Promise(r => setTimeout(r, 90 + Math.random()*120));

        // Основной drag с ease-in-out + overshoot
        const total = steps;
        for (let k = 1; k <= total; k++) {
            const t = k / total;
            const eased = 0.5 * (1 - Math.cos(Math.PI * t));
            const x = startX + (peakX - startX) * eased;
            const y = startY + (Math.random() - 0.5) * 2.4;
            // Шлём И на handle, И на document — Geetest может слушать на обоих
            fire(handle, 'pointermove', x, y);
            fire(document, 'pointermove', x, y);
            fire(handle, 'mousemove', x, y);
            fire(document, 'mousemove', x, y);
            await new Promise(r => setTimeout(r, 6 + Math.random()*18));
        }
        // Коррекция overshoot → end_x
        for (let k = 1; k <= correction; k++) {
            const t = k / correction;
            const x = peakX + (endX - peakX) * t;
            const y = startY + (Math.random() - 0.5) * 1.4;
            fire(handle, 'pointermove', x, y);
            fire(document, 'pointermove', x, y);
            fire(handle, 'mousemove', x, y);
            fire(document, 'mousemove', x, y);
            await new Promise(r => setTimeout(r, 12 + Math.random()*22));
        }
        await new Promise(r => setTimeout(r, 200 + Math.random()*150));
        fire(handle, 'pointerup', endX, startY);
        fire(handle, 'mouseup', endX, startY);
        fire(document, 'pointerup', endX, startY);
        fire(document, 'mouseup', endX, startY);
        return {ok: true, handleClass};
    }
    """
    correction = random.randint(6, 10)
    result = await page.evaluate(
        script,
        {
            "startX": start_x, "startY": start_y,
            "endX": end_x, "peakX": peak_x,
            "steps": n_steps, "correction": correction,
        },
    )
    logger.info("js drag result: %s", result)


async def _solve_captcha_once(page: Page, debug_dir: Path | None) -> CaptchaAttempt | None:
    grabbed = await _grab_captcha_images(page)
    if not grabbed:
        logger.warning("captcha images not found on page")
        return None
    bg_url, piece_url, info = grabbed

    nat_w = int(info["bg_natural"]["w"]) or 1
    nat_h = int(info["bg_natural"]["h"]) or 1
    dom_w = float(info["bg_rect"]["width"]) or float(nat_w)
    dom_h = float(info["bg_rect"]["height"]) or float(nat_h)
    # Позиция пэзла на bg в DOM-пикселях
    piece_y_dom = float(info["piece_rect"]["y"]) - float(info["bg_rect"]["y"])
    piece_x_dom = float(info["piece_rect"]["x"]) - float(info["bg_rect"]["x"])
    # В natural
    piece_y_nat = int(round(piece_y_dom * nat_h / dom_h)) if dom_h else 0
    piece_x_nat = int(round(piece_x_dom * nat_w / dom_w)) if dom_w else 0
    logger.info(
        "captcha rects: bg=%sx%s (dom %.1fx%.1f) piece_on_bg=(%.1f, %.1f) -> nat (%d, %d)",
        nat_w,
        nat_h,
        dom_w,
        dom_h,
        piece_x_dom,
        piece_y_dom,
        piece_x_nat,
        piece_y_nat,
    )

    sol = solve_slider(
        bg_url,
        piece_url,
        piece_y_on_bg=piece_y_nat,
        piece_x_on_bg=piece_x_nat,
        debug_dir=debug_dir,
    )
    dx_dom = to_dom_dx(sol.dx_natural, nat_w, int(round(dom_w)))

    handle_box = await _find_slider_handle_box(page, info["bg_rect"])
    if not handle_box:
        handle_box = {
            "x": float(info["bg_rect"]["x"]) + 4,
            "y": float(info["bg_rect"]["bottom"]) + 25,
            "w": 40,
            "h": 40,
        }
        logger.warning("slider handle not found, using fallback: %s", handle_box)
    logger.info("slider handle box: %s, dx_dom=%d", handle_box, dx_dom)

    start_x = handle_box["x"] + handle_box["w"] / 2
    start_y = handle_box["y"] + handle_box["h"] / 2
    # Коррекция Geetest: handle 1:1 с piece, но при сборке без явного овершута
    # лучше немного НЕДОДАТЬ (человек редко бьёт в точку идеально — перелёты/недолёты
    # сделаны специально). 30+ шагов.
    end_x = start_x + dx_dom

    # ГИБРИДНЫЙ ДРАГ:
    # 1) сначала Playwright mouse.* (для нативных CDP-листенеров) — медленно
    # 2) если handle не сдвинулся (skipping проверка) — добиваем JS dispatch
    # 3) скриншот до/после mouse.up для отладки
    pre_x = start_x - random.randint(40, 90)
    pre_y = start_y - random.randint(8, 22)
    await page.mouse.move(pre_x, pre_y)
    await human_delay(0.25, 0.55)
    await page.mouse.move(start_x, start_y, steps=random.randint(12, 22))
    await human_delay(0.18, 0.45)
    await page.mouse.down()
    await asyncio.sleep(random.uniform(0.12, 0.28))

    # Human-like trail с Bezier-curve и переменной скоростью.
    # Phase 1: быстрый рывок ~70% (acceleration), Phase 2: замедление к цели
    abs_dx = max(8, abs(dx_dom))
    overshoot = max(2, min(12, int(abs_dx * 0.05) + random.randint(1, 4)))
    peak_x = end_x + overshoot

    # Phase 1: основной разгон — 60-70% пути за 50-65% шагов
    phase1_frac = random.uniform(0.6, 0.72)
    phase1_x = start_x + (peak_x - start_x) * phase1_frac
    phase1_steps = max(8, int(abs_dx * 0.25) + random.randint(3, 7))

    # Phase 2: торможение — оставшийся путь
    phase2_steps = max(8, int(abs_dx * 0.30) + random.randint(5, 10))

    prev_y = start_y
    # Phase 1: ease-in (быстрее к концу фазы)
    for k in range(1, phase1_steps + 1):
        t = k / phase1_steps
        eased = t * t  # квадратичное ускорение
        x = start_x + (phase1_x - start_x) * eased
        # Y дрожит, но плавно (низкочастотный шум)
        y_drift = math.sin(k * 0.7) * 1.6 + random.uniform(-0.6, 0.6)
        y = start_y + y_drift
        await page.mouse.move(x, y)
        prev_y = y
        # Короткие задержки в фазе ускорения
        await asyncio.sleep(random.uniform(0.004, 0.012))

    # Микро-пауза в середине (человек чуть-чуть замедляется)
    await asyncio.sleep(random.uniform(0.020, 0.080))

    # Phase 2: ease-out (замедление к пику)
    for k in range(1, phase2_steps + 1):
        t = k / phase2_steps
        eased = 1 - (1 - t) ** 2  # квадратичное замедление
        x = phase1_x + (peak_x - phase1_x) * eased
        y_drift = math.sin(k * 0.5) * 1.2 + random.uniform(-0.5, 0.5)
        y = start_y + y_drift
        await page.mouse.move(x, y)
        prev_y = y
        # Длиннее задержки в фазе торможения
        await asyncio.sleep(random.uniform(0.010, 0.030))

    # Коррекция overshoot обратно к цели
    correction_steps = random.randint(4, 8)
    for k in range(1, correction_steps + 1):
        t = k / correction_steps
        x = peak_x + (end_x - peak_x) * t
        y = prev_y + random.uniform(-0.4, 0.4)
        await page.mouse.move(x, y)
        prev_y = y
        await asyncio.sleep(random.uniform(0.020, 0.045))

    await asyncio.sleep(random.uniform(0.18, 0.42))
    if debug_dir is not None:
        try:
            await page.screenshot(path=str(debug_dir / "before_mouseup.png"), full_page=False)
        except Exception:  # noqa: BLE001
            pass
    await page.mouse.up()
    if debug_dir is not None:
        try:
            await asyncio.sleep(0.15)
            await page.screenshot(path=str(debug_dir / "right_after_mouseup.png"), full_page=False)
        except Exception:  # noqa: BLE001
            pass
    await human_delay(0.4, 0.8)

    # Проверяем: handle сдвинулся?
    new_handle = await _find_slider_handle_box(page, {"left": 0, "right": 9999, "bottom": 9999})
    if new_handle and abs(new_handle["x"] - start_x + handle_box["w"] / 2) < 5:
        # Не сдвинулся → пробуем JS-dispatch на element
        logger.warning("native drag did not move handle; trying JS pointer dispatch")
        try:
            await _js_drag_slider(page, start_x, start_y, dx_dom)
            if debug_dir is not None:
                try:
                    await asyncio.sleep(0.3)
                    await page.screenshot(path=str(debug_dir / "after_jsdrag.png"), full_page=False)
                except Exception:  # noqa: BLE001
                    pass
        except Exception as e:  # noqa: BLE001
            logger.warning("js drag failed: %s", e)

    return CaptchaAttempt(
        attempt=1,
        dx_natural=sol.dx_natural,
        dx_dom=dx_dom,
        confidence=sol.confidence,
        method=sol.method,
        succeeded=False,
        debug_path=sol.debug_path,
    )


async def wait_for_manual_solve(page: Page, timeout: float = 300.0) -> bool:
    """Ждать пока пользователь сам решит капчу (drag слайдера).

    Поллим: есть ли ещё bg-jpeg капчи на странице? Если исчез — решено.
    """
    logger.warning("================================================")
    logger.warning("ВНИМАНИЕ: РУЧНОЕ РЕШЕНИЕ КАПЧИ")
    logger.warning("Пожалуйста, проползите слайдер в видимом браузере.")
    logger.warning("Скрипт ждёт до %d секунд.", int(timeout))
    logger.warning("================================================")
    deadline = time.time() + timeout
    # ВАЖНО: пока ни разу не увидели капчу — НЕ считаем что она "исчезла"
    # (она может ещё не появиться при первом polling'е)
    ever_seen = False
    last_seen = False
    last_email_taken_seen = False
    while time.time() < deadline:
        try:
            probe = await page.evaluate(
                """() => {
                    const text = (document.body.innerText || '').toLowerCase();
                    const promptVisible = text.includes('drag the slider') || text.includes('передвиньте ползунок');
                    let captchaVisible = false;
                    if (promptVisible) {
                        const imgs = Array.from(document.querySelectorAll('img'));
                        captchaVisible = imgs.some(i => {
                            if (!i.src || !i.src.startsWith('data:image/jpeg')) return false;
                            if (i.naturalWidth < 50) return false;
                            const r = i.getBoundingClientRect();
                            return r.width > 0 && r.height > 0;
                        });
                    }
                    const emailTaken = (
                        text.includes('email has already been taken') ||
                        text.includes('email is already taken') ||
                        text.includes('email already exists') ||
                        text.includes('email already taken') ||
                        text.includes('email taken')
                    );
                    // Признак успешного логина
                    const hasDepositCta = (
                        text.includes('пополнить') ||
                        text.includes('deposit') ||
                        text.includes('cashier')
                    );
                    let hasLoginButton = false;
                    const allEls = Array.from(document.querySelectorAll('*'));
                    for (const el of allEls) {
                        if (el.children.length > 0) continue;
                        const t = (el.innerText || el.textContent || '').trim().toLowerCase();
                        if (t === 'login' || t === 'sign up' || t === 'вход' || t === 'войти' || t === 'регистрация') {
                            const r = el.getBoundingClientRect();
                            if (r.top < 80 && r.width > 0 && r.height > 0) { hasLoginButton = true; break; }
                        }
                    }
                    const loggedIn = !hasLoginButton && hasDepositCta;
                    return {captchaVisible, emailTaken, loggedIn};
                }"""
            )
        except Exception:  # noqa: BLE001
            await asyncio.sleep(1.0)
            continue
        # email_taken = капча была решена, форма submitted, но email занят
        if probe["emailTaken"]:
            logger.info("manual captcha: email_taken detected — captcha was solved!")
            return True
        if probe["loggedIn"]:
            logger.info("manual captcha: logged_in detected — captcha was solved!")
            return True
        if probe["captchaVisible"]:
            ever_seen = True
            last_seen = True
        else:
            # Капча НЕ видна СЕЙЧАС
            if ever_seen and last_seen:
                # ВПЕРВЫЕ исчезла после того как мы её видели
                last_seen = False
            elif ever_seen and not last_seen:
                # 2 раза подряд "не видим" после показа = реально решена
                await asyncio.sleep(0.5)
                logger.info("manual captcha disappeared — assuming solved")
                return True
            # Если ever_seen=False — пока просто ждём появления, не делаем ничего
        last_email_taken_seen = probe["emailTaken"]
        await asyncio.sleep(0.6)
    logger.warning("manual captcha timeout exceeded (last email_taken=%s)", last_email_taken_seen)
    return False


async def solve_captcha(page: Page, session_dir: Path, max_attempts: int = 5) -> CaptchaAttempt | None:
    """Несколько попыток. Между попытками ждём, потом жмём refresh."""
    last: CaptchaAttempt | None = None
    for i in range(1, max_attempts + 1):
        debug_dir = session_dir / f"captcha_attempt_{i}"
        attempt = await _solve_captcha_once(page, debug_dir)
        if attempt is None:
            logger.info("no captcha visible (maybe already passed)")
            return None
        attempt.attempt = i
        last = attempt
        # После drag ждём долго (капча может медленно считать результат)
        await human_delay(2.0, 3.5)
        try:
            await take_full_screenshot(page, session_dir / f"02c_after_drag_{i}.png")
        except Exception:  # noqa: BLE001
            pass
        # Проверяем сразу 3 признака:
        # (a) исчезла jpeg-капча
        # (b) появился toast "email taken" (значит капча прошла, форма submitted)
        # (c) появился любой error toast в верху страницы
        signals = await page.evaluate(
            """() => {
                const imgs = Array.from(document.querySelectorAll('img'));
                const hasCaptchaImg = imgs.some(i => i.src && i.src.startsWith('data:image/jpeg') && i.naturalWidth > 50);
                const bodyText = (document.body.innerText || '').toLowerCase();
                const hasEmailTaken = (
                    bodyText.includes('email has already been taken') ||
                    bodyText.includes('email is already taken') ||
                    bodyText.includes('email already exists') ||
                    bodyText.includes('email already taken') ||
                    bodyText.includes('email taken')
                );
                // Любой toast/error в правом верхнем углу
                const errs = Array.from(document.querySelectorAll('[class*=toast i], [class*=error i], [class*=notif i], [role=alert]'));
                let hasAnyError = false;
                for (const el of errs) {
                    const r = el.getBoundingClientRect();
                    if (r.top < 200 && r.width > 0 && r.height > 0) { hasAnyError = true; break; }
                }
                return {hasCaptchaImg, hasEmailTaken, hasAnyError};
            }"""
        )
        logger.info("post-drag signals: %s", signals)
        # Доверяем только: (a) bg-jpeg ушёл (b) email_taken текст явный
        captcha_passed = (not signals["hasCaptchaImg"]) or signals["hasEmailTaken"]
        if captcha_passed:
            attempt.succeeded = True
            logger.info(
                "captcha solved on attempt %d (dx=%d, conf=%.3f) signals=%s",
                i,
                attempt.dx_dom,
                attempt.confidence,
                signals,
            )
            return attempt
        logger.warning(
            "captcha attempt %d failed (dx=%d, conf=%.3f); waiting before retry",
            i,
            attempt.dx_dom,
            attempt.confidence,
        )
        # Обычно после fail капча сама рефрешится с новыми картинками. Даём время.
        await human_delay(2.5, 4.0)
    return last


# ---------- main flows ----------


async def goto_home(page: Page, report: SessionReport, session_dir: Path) -> bool:
    try:
        await page.goto("https://casher35.win/en", wait_until="domcontentloaded", timeout=45_000)
    except PWTimeout:
        report.fatal_error = "timeout on https://casher35.win/en"
        return False
    except Exception as e:  # noqa: BLE001
        report.fatal_error = f"goto error: {e!r}"
        return False
    await human_delay(2.0, 3.2)
    await mouse_jitter(page)
    await detect_anti_bot(page, report)
    report.home_screenshot = await take_full_screenshot(page, session_dir / "01_home.png")
    return True


async def open_signup(page: Page) -> bool:
    for sel in (
        'text="Sign up"',
        'text="SIGN UP"',
        'text="РЕГИСТРАЦИЯ"',
        'button:has-text("Sign up")',
        'div:has-text("Sign up")',
    ):
        try:
            el = await page.wait_for_selector(sel, timeout=4000)
            if el:
                await el.click(timeout=3000)
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


async def fill_signup(page: Page, email_: str, password: str) -> bool:
    try:
        await page.fill('input[placeholder*="email" i], input[name="login"]', email_, timeout=8000)
        await page.fill('input[placeholder="enter password"], input[name="password"]', password, timeout=8000)
        await page.fill('input[placeholder="Repeat password"]', password, timeout=8000)
        # Чекбокс терминов — кликаем label
        try:
            await page.click('input[type="checkbox"]', timeout=3000)
        except Exception:  # noqa: BLE001
            pass
        await human_delay(0.5, 1.2)
        await page.click('button:has-text("Sign up")', timeout=4000)
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("fill_signup failed: %s", e)
        return False


async def detect_post_signup_state(page: Page) -> str:
    """Что видим после сабмита:

    - "logged_in" — мы вошли (кнопок Login/Sign up нет)
    - "email_taken" — появилось «email уже занят»
    - "captcha_still" — модалка капчи всё ещё видна
    - "captcha_failed" — увидели «please drag again» / verify-fail
    - "unknown"
    """
    state = await page.evaluate(
        """() => {
            const t = (document.body.innerText || '').toLowerCase();
            // тосты/ошибки
            const hasEmailTaken = (
                t.includes('email has already been taken') ||
                t.includes('email is already taken') ||
                t.includes('email already exists') ||
                t.includes('\u044d\u0442\u043e\u0442 e-mail \u0443\u0436\u0435') ||
                t.includes('\u044d\u0442\u043e\u0442 email \u0443\u0436\u0435')
            );
            const hasCaptchaText = (
                t.includes('please drag the slider to verify') ||
                t.includes('drag the slider')
            );
            const hasCaptchaFail = (
                t.includes('please try again') ||
                t.includes('verify again') ||
                t.includes('\u043f\u043e\u043f\u0440\u043e\u0431\u0443\u0439\u0442\u0435 \u0435\u0449\u0451 \u0440\u0430\u0437')
            );
            // кнопки Login/Sign up в верхнем меню. Проходим ВСЕ элементы и берём
            // те, что в верхней правой четверти экрана и содержат точный текст.
            const allEls = Array.from(document.querySelectorAll('*'));
            let hasLoginButton = false;
            for (const el of allEls) {
                if (el.children.length > 0) continue;  // только листья (избегаем дублирующих innerText)
                const txt = (el.innerText || el.textContent || '').trim().toLowerCase();
                if (txt === 'login' || txt === 'sign up' || txt === 'вход' || txt === 'войти' || txt === 'регистрация') {
                    const r = el.getBoundingClientRect();
                    if (r.top < 80 && r.width > 0 && r.height > 0) { hasLoginButton = true; break; }
                }
            }
            // Признаки залогиненности: balance ($/руб/€), кнопка Deposit/Пополнить
            const bodyText = (document.body.innerText || '').toLowerCase();
            const hasDepositCta = (
                bodyText.includes('пополнить') ||
                bodyText.includes('deposit') ||
                bodyText.includes('cashier')
            );
            return {
                hasEmailTaken, hasCaptchaText, hasCaptchaFail,
                hasLoginButton, hasDepositCta,
            };
        }"""
    )
    logger.info("post-signup probe: %s", state)
    if state["hasEmailTaken"]:
        return "email_taken"
    if state["hasCaptchaFail"]:
        return "captcha_failed"
    if state["hasCaptchaText"]:
        return "captcha_still"
    # logged_in только если НЕТ login-кнопок И есть признаки кабинета
    if not state["hasLoginButton"] and state["hasDepositCta"]:
        return "logged_in"
    if not state["hasLoginButton"]:
        return "form_closed"  # неизвестное состояние, форма закрыта
    return "unknown"


async def register(
    page: Page,
    report: SessionReport,
    session_dir: Path,
    emails: list[tuple[str, str]],
    *,
    max_email_tries: int = 4,
    manual_captcha: bool = False,
) -> tuple[str | None, str | None]:
    """Пробуем регаться с ротацией emails. Вернём (email, password) если успех."""
    if not await open_signup(page):
        report.fatal_error = "signup button not found"
        return None, None
    await human_delay(1.0, 2.0)
    report.signup_screenshot = await take_full_screenshot(page, session_dir / "02_signup.png")

    for attempt_idx in range(min(max_email_tries, len(emails))):
        email_, password = emails[attempt_idx]
        logger.info("register attempt %d with email=%s", attempt_idx + 1, email_)
        report.notes.append(f"signup attempt {attempt_idx + 1}: {email_}")

        # Очистим поля перед повтором (если они ещё видны)
        for sel in (
            'input[placeholder*="email" i], input[name="login"]',
            'input[placeholder="enter password"], input[name="password"]',
            'input[placeholder="Repeat password"]',
        ):
            try:
                await page.fill(sel, "", timeout=1500)
            except Exception:  # noqa: BLE001
                pass

        if not await fill_signup(page, email_, password):
            report.notes.append(f"fill_signup failed at attempt {attempt_idx + 1}")
            continue

        # Ждём появления капчи
        await human_delay(3.5, 5.0)
        try:
            await take_full_screenshot(page, session_dir / f"02b_captcha_a{attempt_idx + 1}.png")
        except Exception:  # noqa: BLE001
            pass
        if manual_captcha:
            solved = await wait_for_manual_solve(page, timeout=300.0)
            if solved:
                logger.info("manual captcha SOLVED by human at attempt %d", attempt_idx + 1)
                report.notes.append(f"manual captcha solved at attempt {attempt_idx + 1}")
            else:
                logger.warning("manual captcha NOT solved in time")
                report.notes.append(f"manual captcha timeout at attempt {attempt_idx + 1}")
        else:
            cap_attempt = await solve_captcha(page, session_dir / f"a{attempt_idx + 1}")
            if cap_attempt:
                cap_attempt.attempt = attempt_idx * 10 + cap_attempt.attempt
                report.captcha_attempts.append(cap_attempt)

        await human_delay(2.5, 4.0)
        state = await detect_post_signup_state(page)
        logger.info("post-signup state: %s", state)
        report.notes.append(f"state after attempt {attempt_idx + 1}: {state}")
        await take_full_screenshot(page, session_dir / f"03_state_a{attempt_idx + 1}.png")

        if state == "logged_in":
            report.registered = True
            report.email = email_
            return email_, password
        if state == "email_taken":
            # Закроем тост / вернёмся к форме и пробуем следующий email.
            # Самый надёжный способ — перезагрузить страницу.
            logger.info("email %s taken; reloading page for next attempt", email_)
            await human_delay(0.8, 1.4)
            try:
                await page.goto("https://casher35.win/en", wait_until="domcontentloaded", timeout=30_000)
            except Exception:  # noqa: BLE001
                pass
            await human_delay(2.0, 3.0)
            if not await open_signup(page):
                logger.warning("could not reopen signup after reload")
                continue
            await human_delay(1.0, 2.0)
            continue
        if state == "captcha_failed":
            # Даём время на рефреш капчи и ретраим с этой же почтой
            logger.warning("captcha failed at attempt %d", attempt_idx + 1)
            await human_delay(2.0, 3.5)
            cap_attempt2 = await solve_captcha(page, session_dir / f"a{attempt_idx + 1}_retry")
            if cap_attempt2:
                cap_attempt2.attempt = attempt_idx * 10 + 9
                report.captcha_attempts.append(cap_attempt2)
            await human_delay(2.0, 3.5)
            state2 = await detect_post_signup_state(page)
            logger.info("post-retry state: %s", state2)
            if state2 == "logged_in":
                report.registered = True
                report.email = email_
                return email_, password
            if state2 == "email_taken":
                continue
            # иначе — пробуем следующий email после форс-переоткрывания
            await open_signup(page)
            await human_delay(0.8, 1.6)
            continue
        if state == "captcha_still" or state == "unknown":
            # Капча залипла — перезагружаем страницу для чистого состояния
            logger.warning("state=%s after solve; reloading page", state)
            try:
                await page.goto("https://casher35.win/en", wait_until="domcontentloaded", timeout=30_000)
            except Exception:  # noqa: BLE001
                pass
            await human_delay(2.0, 3.0)
            if not await open_signup(page):
                logger.warning("could not reopen signup after reload")
                continue
            await human_delay(1.0, 2.0)
            continue

    await take_full_screenshot(page, session_dir / "03_after_signup.png")
    return None, None


async def open_cashier(page: Page, report: SessionReport, session_dir: Path) -> bool:
    candidates = [
        'button:has-text("Пополнить")',
        'a:has-text("Пополнить")',
        'button:has-text("Deposit")',
        'a:has-text("Deposit")',
        '[data-action="deposit"]',
        'button:has-text("Касса")',
    ]
    for sel in candidates:
        try:
            el = await page.query_selector(sel)
            if el:
                await el.scroll_into_view_if_needed(timeout=3000)
                await human_delay(0.4, 1.0)
                await el.click(timeout=5000)
                logger.info("clicked deposit via selector: %s", sel)
                await human_delay(1.5, 3.0)
                report.cashier_screenshot = await take_full_screenshot(
                    page, session_dir / "04_cashier.png"
                )
                return True
        except Exception as e:  # noqa: BLE001
            logger.debug("selector %s failed: %s", sel, e)
    report.fatal_error = "deposit button not found post-register"
    return False


async def probe_methods(page: Page, report: SessionReport, session_dir: Path) -> None:
    """Перебрать кнопки методов оплаты, по каждому скриншот + extract."""
    try:
        method_handles = await page.evaluate(
            """() => {
                const root = document.querySelector('[class*="cashier" i], [class*="deposit" i], dialog, [role="dialog"]') || document.body;
                const btns = Array.from(root.querySelectorAll('button, [role="button"], [class*="method" i]'));
                return btns.map(b => ({label: (b.innerText||'').trim().slice(0,80)})).filter(x => x.label.length > 0);
            }"""
        )
        labels = [m["label"] for m in method_handles][:30]
        report.methods_listed = labels
        logger.info("methods listed: %s", labels)
    except Exception as e:  # noqa: BLE001
        logger.warning("methods enumeration failed: %s", e)


# ---------- session runner ----------


async def run_session(
    pw: Playwright,
    proxy_ip: str | None,
    session_dir: Path,
    user_data_dir: Path,
    email_creds: tuple[str, str] | None,
    phase: str,
    headless: bool,
    email_pool: list[tuple[str, str]] | None = None,
    manual_captcha: bool = False,
) -> SessionReport:
    report = SessionReport(ip=proxy_ip or "direct", started_at=time.time(), phase=phase)
    if email_creds:
        report.email = email_creds[0]
    # Пул почт, из которых register может выбрать свободную. Начинаем с выбранной
    # для сессии, добавляем остальные в случае если первая занята.
    all_emails_pool: list[tuple[str, str]] = []
    if email_creds:
        all_emails_pool.append(email_creds)
    if email_pool:
        for ec in email_pool:
            if ec not in all_emails_pool:
                all_emails_pool.append(ec)
    proxy_cfg = None
    if proxy_ip:
        proxy_url = f"http://{proxy_ip}:{PROXY_PORT_HTTP}"
        proxy_cfg = {"server": proxy_url, "username": PROXY_USER, "password": PROXY_PASS}
        logger.info("starting session via proxy %s", proxy_url)
    else:
        logger.info("starting session WITHOUT proxy (direct IP)")

    context: BrowserContext | None = None
    try:
        launch_kwargs = {
            "user_data_dir": str(user_data_dir),
            "headless": headless,
            "viewport": {"width": 1366, "height": 768},
            "locale": "ru-RU",
            "timezone_id": "Europe/Moscow",
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
            "user_agent": USER_AGENT,
        }
        if proxy_cfg:
            launch_kwargs["proxy"] = proxy_cfg
        context = await pw.chromium.launch_persistent_context(**launch_kwargs)
        page = context.pages[0] if context.pages else await context.new_page()
        try:
            await stealth_async(page, StealthConfig())
        except Exception as e:  # noqa: BLE001
            logger.warning("stealth_async failed: %s", e)

        if not await goto_home(page, report, session_dir):
            return report
        if phase in ("open",):
            return report

        if email_creds:
            registered_email, registered_password = await register(
                page, report, session_dir, all_emails_pool,
                manual_captcha=manual_captcha,
            )
            # Сохраним cookies/storage сразу после регистрации
            if registered_email:
                storage_path = session_dir / "auth_state.json"
                try:
                    state = await context.storage_state()
                    storage_path.write_text(json.dumps(state, ensure_ascii=False, indent=2))
                    logger.info("storage state saved -> %s", storage_path)
                    # Также копируем в общую auth-папку для следующих ранов
                    common_auth = OUT_ROOT / "auth_state_latest.json"
                    common_auth.write_text(json.dumps(state, ensure_ascii=False, indent=2))
                    logger.info("storage state ALSO -> %s", common_auth)
                except Exception as e:  # noqa: BLE001
                    logger.warning("storage_state save failed: %s", e)
            if not registered_email:
                logger.warning("registration did not confirm logged-in state")
            else:
                logger.info("registration appears successful as %s", registered_email)
            if phase == "register":
                return report
            if not registered_email:
                return report

            # IMAP verification (если casher шлёт письмо)
            if phase in ("verify", "all"):
                logger.info("polling IMAP for verification email (90s)...")
                ve = await asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda: wait_for_verification(
                        registered_email,
                        registered_password,
                        sender_domain="casher",
                        timeout=90,
                    ),
                )
                if ve and ve.confirm_links:
                    report.verified = True
                    report.verification_link = ve.confirm_links[0]
                    logger.info("opening verification link: %s", ve.confirm_links[0])
                    try:
                        await page.goto(ve.confirm_links[0], wait_until="domcontentloaded", timeout=30_000)
                        await human_delay(2.0, 3.5)
                        await take_full_screenshot(page, session_dir / "05_verified.png")
                    except Exception as e:  # noqa: BLE001
                        logger.warning("verification link failed: %s", e)
                else:
                    report.notes.append("no verification email within 90s")

        if phase in ("cashier", "methods", "all"):
            await open_cashier(page, report, session_dir)
        if phase in ("methods", "all"):
            await probe_methods(page, report, session_dir)
    except Exception as e:  # noqa: BLE001
        report.fatal_error = repr(e)
        logger.exception("session crashed: %s", e)
    finally:
        if context:
            try:
                await context.close()
            except Exception:  # noqa: BLE001
                pass
        report.finished_at = time.time()

    (session_dir / "report.json").write_text(
        json.dumps(asdict(report), ensure_ascii=False, indent=2)
    )
    return report


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sessions", type=int, default=1, help="Сколько разных IP пройти")
    parser.add_argument("--proxy", type=str, default=None, help="Использовать только этот IP (или 'none')")
    parser.add_argument("--email", type=str, default=None, help="Принудительно указать email из пула")
    parser.add_argument(
        "--phase",
        choices=["open", "register", "verify", "cashier", "methods", "all"],
        default="all",
    )
    parser.add_argument("--headless", action="store_true", default=False)
    parser.add_argument(
        "--manual-captcha",
        action="store_true",
        default=False,
        help="Ждать ручного решения капчи (для PoC c видимым браузером)",
    )
    args = parser.parse_args()

    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    run_id = time.strftime("%Y%m%dT%H%M%S")
    run_dir = OUT_ROOT / f"run_{run_id}"
    run_dir.mkdir(parents=True, exist_ok=True)

    if args.proxy == "none":
        proxies: list[str | None] = [None]
    elif args.proxy:
        proxies = [args.proxy]
    else:
        proxies = list(load_proxies())
        random.shuffle(proxies)
        proxies = proxies[: args.sessions] or [None]

    email_pool = load_emails()
    if not email_pool:
        logger.error("email pool is empty (%s)", EMAILS_FILE)
        return 2

    reports: list[SessionReport] = []
    async with async_playwright() as pw:
        for i, ip in enumerate(proxies):
            ip_label = (ip or "direct").replace(".", "_")
            session_dir = run_dir / f"s{i:02d}_{ip_label}"
            session_dir.mkdir(parents=True, exist_ok=True)
            ud_dir = session_dir / "_user_data"
            ud_dir.mkdir(parents=True, exist_ok=True)
            # уникальный email на каждую сессию
            creds = email_pool[i % len(email_pool)] if args.phase != "open" else None
            r = await run_session(
                pw, ip, session_dir, ud_dir, creds, args.phase, args.headless,
                email_pool=email_pool,
                manual_captcha=args.manual_captcha,
            )
            reports.append(r)

    summary = {
        "run_dir": str(run_dir.relative_to(REPO_ROOT)),
        "sessions": len(reports),
        "ok_sessions": sum(1 for r in reports if not r.fatal_error),
        "registered": sum(1 for r in reports if r.registered),
        "verified": sum(1 for r in reports if r.verified),
        "captcha_attempts_total": sum(len(r.captcha_attempts) for r in reports),
        "captcha_success": sum(
            1 for r in reports for a in r.captcha_attempts if a.succeeded
        ),
        "all_phones": sorted({p for r in reports for s in r.methods for p in s.extracted_phones}),
        "all_cards": sorted({c for r in reports for s in r.methods for c in s.extracted_cards}),
        "all_methods_seen": sorted({m for r in reports for m in r.methods_listed}),
        "fatal_errors": [r.fatal_error for r in reports if r.fatal_error],
        "anti_bot_markers": sorted({m for r in reports for m in r.detected_anti_bot}),
        "per_session": [
            {
                "ip": r.ip,
                "email": r.email,
                "registered": r.registered,
                "verified": r.verified,
                "captcha_attempts": [asdict(a) for a in r.captcha_attempts],
                "methods_listed": r.methods_listed,
                "fatal_error": r.fatal_error,
                "notes": r.notes,
            }
            for r in reports
        ],
    }
    (run_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2)
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
