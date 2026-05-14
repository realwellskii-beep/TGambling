"""Клиент rucaptcha.com для слайдер-капч через CoordinatesTask.

Идея:
- Загружаем bg-image как `body` (картинка где НАДО найти дырку).
- piece-image отправляем как `imgInstructions` (картинка-подсказка
  для работника: «вот эта фигура — найди такую же дырку в фоне»).
- Получаем координаты клика → используем X как target_x на bg.

Документация: https://rucaptcha.com/api-docs/coordinates
"""

from __future__ import annotations

import base64
import logging
import os
import time
from dataclasses import dataclass

import requests

logger = logging.getLogger(__name__)

API_BASE = "https://api.rucaptcha.com"


@dataclass
class RuCaptchaResult:
    x: int
    y: int
    cost: str | None = None
    task_id: int | None = None


class RuCaptchaError(Exception):
    pass


def _api_key() -> str:
    key = os.getenv("RUCAPTCHA_API_KEY", "").strip()
    if not key:
        raise RuCaptchaError("RUCAPTCHA_API_KEY not set in environment")
    return key


def _strip_data_url(b64_or_data_url: str) -> str:
    if b64_or_data_url.startswith("data:"):
        _, _, body = b64_or_data_url.partition(",")
        return body
    return b64_or_data_url


def solve_slider_coordinates(
    bg_image_b64: str | bytes,
    piece_image_b64: str | bytes,
    *,
    comment: str = "Кликни в центр пустого места (дырки) на фоне, в которое подходит пазл-фигура из инструкции",
    timeout: float = 120.0,
    poll_interval: float = 4.0,
) -> RuCaptchaResult:
    """Отправить bg-image + piece-image в rucaptcha, вернуть x,y."""
    if isinstance(bg_image_b64, bytes):
        bg_b64 = base64.b64encode(bg_image_b64).decode()
    else:
        bg_b64 = _strip_data_url(bg_image_b64)
    if isinstance(piece_image_b64, bytes):
        piece_b64 = base64.b64encode(piece_image_b64).decode()
    else:
        piece_b64 = _strip_data_url(piece_image_b64)

    create_payload = {
        "clientKey": _api_key(),
        "task": {
            "type": "CoordinatesTask",
            "body": bg_b64,
            "imgInstructions": piece_b64,
            "comment": comment,
            "minClicks": 1,
            "maxClicks": 1,
        },
    }
    try:
        r = requests.post(f"{API_BASE}/createTask", json=create_payload, timeout=20)
        r.raise_for_status()
    except requests.RequestException as e:
        raise RuCaptchaError(f"createTask request failed: {e!r}") from e
    data = r.json()
    if data.get("errorId"):
        raise RuCaptchaError(
            f"createTask error: errorId={data.get('errorId')} "
            f"code={data.get('errorCode')} desc={data.get('errorDescription')}"
        )
    task_id = data.get("taskId")
    if not task_id:
        raise RuCaptchaError(f"createTask: no taskId in response: {data!r}")
    logger.info("rucaptcha: created task %s (cost will be ~0.001-0.005 USD)", task_id)

    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(poll_interval)
        try:
            rr = requests.post(
                f"{API_BASE}/getTaskResult",
                json={"clientKey": _api_key(), "taskId": task_id},
                timeout=20,
            )
            rr.raise_for_status()
        except requests.RequestException as e:
            logger.warning("rucaptcha poll request failed: %s", e)
            continue
        d = rr.json()
        if d.get("errorId"):
            raise RuCaptchaError(
                f"getTaskResult error: errorId={d.get('errorId')} "
                f"code={d.get('errorCode')} desc={d.get('errorDescription')}"
            )
        status = d.get("status")
        if status == "processing":
            logger.debug("rucaptcha task %s still processing", task_id)
            continue
        if status == "ready":
            sol = d.get("solution", {})
            coords = sol.get("coordinates") or []
            if not coords:
                raise RuCaptchaError(f"empty coordinates: {sol!r}")
            c0 = coords[0]
            return RuCaptchaResult(
                x=int(c0["x"]),
                y=int(c0["y"]),
                cost=str(d.get("cost", "")),
                task_id=int(task_id),
            )
    raise RuCaptchaError(f"rucaptcha task {task_id} timed out after {timeout}s")


def get_balance() -> float | None:
    """Проверить баланс (USD). Удобно для логирования."""
    try:
        r = requests.post(
            f"{API_BASE}/getBalance",
            json={"clientKey": _api_key()},
            timeout=10,
        )
        r.raise_for_status()
        d = r.json()
        if d.get("errorId"):
            logger.warning("rucaptcha getBalance error: %s", d)
            return None
        return float(d.get("balance", 0))
    except Exception as e:  # noqa: BLE001
        logger.warning("rucaptcha getBalance failed: %s", e)
        return None
