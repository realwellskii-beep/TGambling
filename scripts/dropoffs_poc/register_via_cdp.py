"""Подключиться к существующему Chrome через CDP и зарегистрироваться с ручным решением капчи.

ИСПОЛЬЗОВАНИЕ:
    .venv/bin/python scripts/dropoffs_poc/register_via_cdp.py

Ожидание:
- Открытый Devin Chrome на порту 29229
- Пользователь видит окно через Desktop tab
- Скрипт навигирует на casher35.win, заполняет форму, ждёт пока пользователь
  проползёт капчу. После успеха сохраняет cookies в data/dropoffs/casher35/auth_state_latest.json
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from pathlib import Path

from playwright.async_api import async_playwright

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("register_cdp")

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
OUT_DIR = REPO_ROOT / "data" / "dropoffs" / "casher35"
OUT_DIR.mkdir(parents=True, exist_ok=True)

EMAILS_FILE = Path(__file__).resolve().parent / ".secrets" / "emails_working.txt"
CDP_URL = "http://localhost:29229"


def load_emails() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if not EMAILS_FILE.exists():
        return out
    for ln in EMAILS_FILE.read_text().splitlines():
        ln = ln.strip()
        if not ln or ";" not in ln:
            continue
        em, pwd = ln.split(";", 1)
        out.append((em.strip(), pwd.strip()))
    return out


async def main() -> int:
    emails = load_emails()
    if not emails:
        logger.error("email pool empty: %s", EMAILS_FILE)
        return 2

    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.connect_over_cdp(CDP_URL)
        except Exception as e:  # noqa: BLE001
            logger.error("could not connect to CDP at %s: %s", CDP_URL, e)
            return 3
        contexts = browser.contexts
        if not contexts:
            logger.error("no contexts in existing browser")
            return 4
        context = contexts[0]
        pages = context.pages
        page = pages[0] if pages else await context.new_page()
        logger.info("connected; using page url=%s", page.url)

        # Перейти на casher35
        try:
            await page.goto("https://casher35.win/en", wait_until="domcontentloaded", timeout=60_000)
        except Exception as e:  # noqa: BLE001
            logger.warning("goto failed: %s", e)
        await asyncio.sleep(2.5)

        # Открыть signup
        opened = False
        for sel in (
            'button:has-text("Sign up")',
            'button:has-text("SIGN UP")',
            'button:has-text("Регистрация")',
            'a:has-text("Sign up")',
            'div:has-text("Sign up")',
        ):
            try:
                el = page.locator(sel).first
                if await el.count() == 0:
                    continue
                await el.click(timeout=4000)
                opened = True
                logger.info("opened signup via: %s", sel)
                break
            except Exception:  # noqa: BLE001
                continue
        if not opened:
            logger.error("could not open signup form — manual mode required")
            return 5
        await asyncio.sleep(1.5)

        # Подбираем email — пробуем каждый, если попадётся "email taken", идём дальше
        for em, pwd in emails:
            logger.info("trying email: %s", em)
            try:
                email_sel = 'input[name="login"][type="text"]:visible'
                pwd_sel = 'input[name="password"][type="password"]:visible'
                repeat_sel = 'input[placeholder*="Repeat" i][type="password"]:visible'
                # очистим поля
                for sel in (email_sel, pwd_sel, repeat_sel):
                    try:
                        await page.fill(sel, "", timeout=1500)
                    except Exception:  # noqa: BLE001
                        pass
                await page.fill(email_sel, em, timeout=4000)
                await asyncio.sleep(0.6)
                await page.fill(pwd_sel, pwd, timeout=4000)
                await asyncio.sleep(0.4)
                # повторение пароля
                try:
                    await page.fill(repeat_sel, pwd, timeout=3000)
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(0.4)
                # Чекбокс terms
                try:
                    chk = page.locator('input[type="checkbox"]').first
                    is_checked = await chk.is_checked()
                    if not is_checked:
                        # клик по label или прямо по input
                        try:
                            await chk.check(timeout=2000)
                        except Exception:  # noqa: BLE001
                            await page.evaluate(
                                "() => { const c = document.querySelector('input[type=checkbox]'); if (c) { c.checked = true; c.dispatchEvent(new Event('change', {bubbles:true})); } }"
                            )
                except Exception as e:  # noqa: BLE001
                    logger.warning("checkbox: %s", e)
                await asyncio.sleep(0.5)
                # Sign up button
                btn = page.locator('button[type="submit"], button:has-text("Sign up")').first
                await btn.click(timeout=5000)
                logger.info("submitted; waiting for captcha or response...")
            except Exception as e:  # noqa: BLE001
                logger.warning("form fill failed: %s", e)
                continue

            # Ждём 5 минут пока человек решит капчу ИЛИ появится email_taken/logged_in
            deadline = time.time() + 300.0
            ever_seen = False
            last_seen = False
            outcome = None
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
                            const emailTaken = text.includes('email has already been taken') ||
                                               text.includes('email is already taken') ||
                                               text.includes('email already exists') ||
                                               text.includes('email already taken');
                            const hasDepositCta = text.includes('пополнить') ||
                                                  text.includes('deposit') ||
                                                  text.includes('cashier');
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
                if probe["emailTaken"]:
                    logger.warning("email taken: %s — moving to next", em)
                    outcome = "email_taken"
                    break
                if probe["loggedIn"]:
                    logger.info("LOGGED IN! email=%s — saving auth state", em)
                    outcome = "logged_in"
                    break
                if probe["captchaVisible"]:
                    ever_seen = True
                    last_seen = True
                else:
                    if ever_seen and last_seen:
                        last_seen = False
                    elif ever_seen and not last_seen:
                        await asyncio.sleep(1.0)
                        # ещё одна проверка — может появилось logged_in?
                        try:
                            probe2 = await page.evaluate(
                                """() => {
                                    const text = (document.body.innerText || '').toLowerCase();
                                    const hasDepositCta = text.includes('пополнить') || text.includes('deposit') || text.includes('cashier');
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
                                    return {loggedIn: !hasLoginButton && hasDepositCta};
                                }"""
                            )
                            if probe2["loggedIn"]:
                                outcome = "logged_in"
                                logger.info("LOGGED IN (after captcha)! saving auth state")
                                break
                        except Exception:  # noqa: BLE001
                            pass
                        # Капча исчезла, но logged_in не появился — возможно успех но страница ещё грузится
                        await asyncio.sleep(2.0)
                        outcome = "captcha_solved"
                        break
                await asyncio.sleep(0.6)

            if outcome == "logged_in" or outcome == "captcha_solved":
                # сохраняем cookies+storage
                try:
                    state = await context.storage_state()
                    out_path = OUT_DIR / "auth_state_latest.json"
                    out_path.write_text(json.dumps(state, ensure_ascii=False, indent=2))
                    logger.info("storage state saved -> %s", out_path)
                    # отдельный файл с email
                    creds_path = OUT_DIR / "auth_creds_latest.json"
                    creds_path.write_text(json.dumps({"email": em, "password": pwd, "saved_at": time.time()}, ensure_ascii=False, indent=2))
                    logger.info("creds saved -> %s", creds_path)
                except Exception as e:  # noqa: BLE001
                    logger.error("storage_state save failed: %s", e)
                # делаем скриншот текущего экрана
                try:
                    await page.screenshot(path=str(OUT_DIR / f"after_register_{int(time.time())}.png"), full_page=True)
                except Exception:  # noqa: BLE001
                    pass
                return 0
            elif outcome == "email_taken":
                # перезагрузим страницу и попробуем следующий email
                try:
                    await page.goto("https://casher35.win/en", wait_until="domcontentloaded", timeout=30_000)
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(2.0)
                # переоткроем signup
                for sel in ('button:has-text("Sign up")', 'button:has-text("SIGN UP")', 'div:has-text("Sign up")'):
                    try:
                        await page.locator(sel).first.click(timeout=4000)
                        break
                    except Exception:  # noqa: BLE001
                        continue
                await asyncio.sleep(1.5)
                continue
            else:
                logger.warning("timed out waiting for human captcha solve")
                return 6

        logger.error("ran out of emails without successful registration")
        return 7


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
