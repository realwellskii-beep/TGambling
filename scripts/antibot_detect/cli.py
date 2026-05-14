"""CLI для antibot-detect.

Примеры:

    # одиночный URL, только fast-probe
    python scripts/antibot_detect/cli.py https://casher35.win --no-deep

    # одиночный URL с принудительным deep
    python scripts/antibot_detect/cli.py https://casher35.win --deep

    # батч из файла, JSON-отчёт в файл
    python scripts/antibot_detect/cli.py --batch alive.txt --out report.json --workers 8

    # через прокси
    python scripts/antibot_detect/cli.py https://x.com --proxy http://u:p@1.2.3.4:8000
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from detector import detect  # noqa: E402

logger = logging.getLogger("antibot_detect")


def _summary_line(d: dict) -> str:
    if d.get("error"):
        return f"{d['url']}  ERROR  {d['error']}"
    top = d.get("verdicts", [])[:3]
    if not top:
        return f"{d['url']}  no_known_signals  status={d.get('fast_status')}"
    parts = [f"{v['vendor']}({v['score']})" for v in top]
    return f"{d['url']}  status={d.get('fast_status')}  -> " + ", ".join(parts)


def _run_one(
    url: str,
    *,
    deep: bool,
    no_deep: bool,
    proxy: str | None,
    user_agent: str | None,
    headless: bool,
) -> dict:
    try:
        res = detect(
            url,
            deep=deep,
            no_deep=no_deep,
            proxy=proxy,
            user_agent=user_agent,
            headless=headless,
        )
        return res.to_dict()
    except Exception as e:  # noqa: BLE001
        logger.exception("detect failed for %s", url)
        return {"url": url, "error": f"{type(e).__name__}: {e}", "verdicts": []}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Antibot / WAF / Captcha stack detector (PerimeterX, DataDome, Cloudflare BM, "
        "Akamai BM, Imperva, Kasada, F5/Shape, AWS WAF, Geetest, hCaptcha, reCAPTCHA, Arkose)."
    )
    p.add_argument("url", nargs="?", help="URL для одиночной проверки")
    p.add_argument("--batch", help="Файл со списком URL (по одному на строку, # — комментарий)")
    p.add_argument("--out", help="Куда писать JSON-отчёт (по умолчанию stdout)")
    p.add_argument(
        "--deep", action="store_true", help="Принудительно запустить browser_probe (Playwright)"
    )
    p.add_argument(
        "--no-deep",
        action="store_true",
        help="НЕ запускать browser_probe, даже при low confidence (только fast-probe)",
    )
    p.add_argument("--proxy", help="proxy URI: http://user:pass@host:port или socks5://...")
    p.add_argument("--user-agent")
    p.add_argument(
        "--headed",
        action="store_true",
        help="Запускать Playwright не в headless (видимый Chromium)",
    )
    p.add_argument("--workers", type=int, default=4, help="Параллелизм в batch-режиме")
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    if not args.url and not args.batch:
        p.error("укажи URL или --batch <file>")
    if args.deep and args.no_deep:
        p.error("--deep и --no-deep взаимоисключающие")

    urls: list[str] = []
    if args.batch:
        for ln in Path(args.batch).read_text().splitlines():
            s = ln.strip()
            if not s or s.startswith("#"):
                continue
            urls.append(s)
    elif args.url:
        urls = [args.url]

    headless = not args.headed
    results: list[dict] = []

    def _wrap(u: str) -> dict:
        d = _run_one(
            u,
            deep=args.deep,
            no_deep=args.no_deep,
            proxy=args.proxy,
            user_agent=args.user_agent,
            headless=headless,
        )
        print(_summary_line(d), file=sys.stderr)
        return d

    if len(urls) == 1:
        results.append(_wrap(urls[0]))
    else:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            futures = {ex.submit(_wrap, u): u for u in urls}
            for fut in as_completed(futures):
                results.append(fut.result())

    payload = {"results": results}
    out_json = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(out_json, encoding="utf-8")
        print(f"written {args.out}", file=sys.stderr)
    else:
        print(out_json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
