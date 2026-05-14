"""Solver слайдер-капчи (puzzle piece + background).

Идея:
- В DOM два <img>: фон (jpeg) с тёмным «отверстием» и сам пазл (png c альфой).
- Нужно сосчитать `dx` — насколько подвинуть ползунок (он же двигает кусочек
  вдоль X) так, чтобы кусочек попал в отверстие.
- Используем OpenCV: на canny-эджах фона ищем шаблон — края кусочка (через
  альфу). Берём X лучшего совпадения, минус начальный X кусочка.

Возвращаем dx в пикселях НА РАЗМЕРЕ ИЗОБРАЖЕНИЯ. Если рендер-ширина в DOM
отличается от naturalWidth, нужно пересчитать (см. `to_dom_dx`).
"""

from __future__ import annotations

import base64
import logging
import os
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class CaptchaSolution:
    dx_natural: int  # сдвиг в пикселях ОРИГИНАЛЬНОГО фона
    confidence: float
    method: str
    debug_path: str | None = None


def _b64_to_cv(data_url: str) -> np.ndarray:
    """data:image/...;base64,XXX → cv2 BGR(A) ndarray."""
    if "," in data_url:
        data_url = data_url.split(",", 1)[1]
    raw = base64.b64decode(data_url)
    arr = np.frombuffer(raw, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError("imdecode returned None")
    return img


def _piece_cropped(
    piece_bgra: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, tuple[int, int, int, int]]:
    """Обрезать piece по alpha-bbox; вернуть (gray, edges, mask, bbox).

    mask — бинарный (255 там где пэзл непрозрачен).
    """
    if piece_bgra.shape[-1] == 4:
        alpha = piece_bgra[:, :, 3]
    else:
        gray_full = cv2.cvtColor(piece_bgra, cv2.COLOR_BGR2GRAY)
        alpha = (gray_full > 5).astype(np.uint8) * 255

    ys, xs = np.where(alpha > 10)
    if len(xs) == 0:
        raise ValueError("piece alpha empty")
    x0, x1 = int(xs.min()), int(xs.max() + 1)
    y0, y1 = int(ys.min()), int(ys.max() + 1)
    cropped = piece_bgra[y0:y1, x0:x1]
    if cropped.shape[-1] >= 3:
        gray = cv2.cvtColor(cropped[:, :, :3], cv2.COLOR_BGR2GRAY)
    else:
        gray = cropped
    edges = cv2.Canny(gray, 50, 150)
    mask = (alpha[y0:y1, x0:x1] > 10).astype(np.uint8) * 255
    return gray, edges, mask, (x0, y0, x1, y1)


def solve_slider(
    bg_data_url: str,
    piece_data_url: str,
    *,
    piece_y_on_bg: int | None = None,
    piece_x_on_bg: int | None = None,
    debug_dir: Path | None = None,
    use_rucaptcha: bool | None = None,
) -> CaptchaSolution:
    """Найти dx (в пикселях оригинального фона).

    Алгоритм:
    1. Если есть RUCAPTCHA_API_KEY и use_rucaptcha != False — пробуем rucaptcha
       (он стабильнее и сам даёт x-координату центра дырки).
    2. Иначе/при провале — OpenCV template matching (mask + inverted + edge).
    3. dx = hole_x - piece_x_on_bg.
    """
    bg = _b64_to_cv(bg_data_url)
    piece = _b64_to_cv(piece_data_url)
    logger.info(
        "captcha images: bg=%s piece=%s piece_y_on_bg=%s piece_x_on_bg=%s",
        bg.shape,
        piece.shape,
        piece_y_on_bg,
        piece_x_on_bg,
    )

    # ---------- RuCaptcha (если ключ есть) ----------
    rucaptcha_enabled = use_rucaptcha
    if rucaptcha_enabled is None:
        rucaptcha_enabled = bool(os.getenv("RUCAPTCHA_API_KEY"))
    if rucaptcha_enabled:
        try:
            from rucaptcha_client import (  # noqa: PLC0415
                RuCaptchaError,
                solve_slider_coordinates,
            )

            res = solve_slider_coordinates(bg_data_url, piece_data_url)
            piece_w_eff = piece.shape[1]  # full piece width
            # Координата клика — центр дырки. Top-left дырки = x - piece_w/2.
            hole_x = max(0, res.x - piece_w_eff // 2)
            dx = int(hole_x - (piece_x_on_bg or 0))
            if dx < 0:
                dx = 0
            logger.info(
                "rucaptcha: click=(%d,%d) → hole_top_left_x=%d dx=%d (task=%s, cost=%s)",
                res.x, res.y, hole_x, dx, res.task_id, res.cost,
            )
            debug_path = None
            if debug_dir is not None:
                debug_dir.mkdir(parents=True, exist_ok=True)
                annotated = bg.copy()
                cv2.circle(annotated, (res.x, res.y), 6, (0, 0, 255), 2)
                cv2.rectangle(
                    annotated,
                    (hole_x, max(0, (piece_y_on_bg or 0))),
                    (hole_x + piece_w_eff, min(bg.shape[0], (piece_y_on_bg or 0) + piece.shape[0])),
                    (0, 255, 0), 2,
                )
                debug_path = str(debug_dir / "captcha_solution.png")
                cv2.imwrite(debug_path, annotated)
                cv2.imwrite(str(debug_dir / "captcha_bg.png"), bg)
                cv2.imwrite(str(debug_dir / "captcha_piece.png"), piece)
            return CaptchaSolution(
                dx_natural=dx, confidence=0.99, method="rucaptcha", debug_path=debug_path,
            )
        except ImportError as e:
            logger.warning("rucaptcha_client not importable: %s", e)
        except RuCaptchaError as e:
            logger.warning("rucaptcha failed, falling back to OpenCV: %s", e)
        except Exception as e:  # noqa: BLE001
            logger.warning("rucaptcha exception, falling back: %s", e)

    piece_gray, piece_edges, piece_mask, piece_bbox = _piece_cropped(piece)
    p_h, p_w = piece_gray.shape

    bg_gray = cv2.cvtColor(bg[:, :, :3], cv2.COLOR_BGR2GRAY)
    bg_edges = cv2.Canny(bg_gray, 50, 150)

    if piece_y_on_bg is None:
        piece_y_on_bg = max(0, (bg.shape[0] - p_h) // 2)
    band_top = max(0, piece_y_on_bg - 8)
    band_bot = min(bg.shape[0], piece_y_on_bg + p_h + 8)
    if band_bot - band_top < p_h:
        band_top = max(0, bg.shape[0] - p_h - 10)
        band_bot = bg.shape[0]

    piece_x_on_bg = piece_x_on_bg if piece_x_on_bg is not None else 0
    search_left = max(0, piece_x_on_bg + p_w - 5)
    if search_left >= bg.shape[1] - p_w:
        search_left = piece_x_on_bg
    band_gray = bg_gray[band_top:band_bot, search_left:]
    band_edges = bg_edges[band_top:band_bot, search_left:]

    candidates: list[tuple[float, int, str]] = []

    # Метод 1: matchTemplate с mask (альфа пэзла) на grayscale фоне.
    # Дырка — это затемнённый силуэт piece, маскирует позиции вне piece.
    if band_gray.shape[0] >= p_h and band_gray.shape[1] >= p_w:
        # SQDIFF_NORMED ищет САМОЕ ПОХОЖЕЕ; рассвет piece может не совпадать с дыркой по
        # цвету, поэтому ищем ИНВЕРСИЮ (в дырке пиксели ТЕМНЕЕ piece). Пробуем разные
        # варианты и берём самый уверенный.
        try:
            res_mask = cv2.matchTemplate(
                band_gray, piece_gray, cv2.TM_CCOEFF_NORMED, mask=piece_mask
            )
            _, mval, _, mloc = cv2.minMaxLoc(res_mask)
            candidates.append((float(mval), search_left + mloc[0], "mask_ccoeff"))
        except cv2.error as exc:  # noqa: BLE001
            logger.warning("mask_ccoeff failed: %s", exc)

        # Инвертированный piece (дырка тёмная, piece яркий — так больше шансов)
        try:
            inv_piece = 255 - piece_gray
            res_inv = cv2.matchTemplate(
                band_gray, inv_piece, cv2.TM_CCOEFF_NORMED, mask=piece_mask
            )
            _, ival, _, iloc = cv2.minMaxLoc(res_inv)
            candidates.append((float(ival), search_left + iloc[0], "mask_ccoeff_inverted"))
        except cv2.error:
            pass

        # Поиск "самого тёмного" региона piece-shape: бьём piece_mask по bg_gray
        # и среднее с маской; где среднее МИНИМАЛЬНОЕ — там дырка.
        try:
            mask_f = (piece_mask > 0).astype(np.float32)
            mask_sum = float(mask_f.sum())
            if mask_sum > 0:
                conv = cv2.matchTemplate(
                    band_gray, np.zeros_like(piece_gray), cv2.TM_SQDIFF, mask=piece_mask
                )
                # conv[y,x] = sum((I[y..y+h, x..x+w] - 0)^2 * mask) → сумма яркостей^2 в mask.
                # Средняя яркость = sqrt(conv / mask_sum). Минимум — самый тёмный регион.
                _, _, mloc, _ = cv2.minMaxLoc(conv)  # min location
                # confidence — обратно пропорционально средней яркости
                min_val = float(conv[mloc[1], mloc[0]])
                mean_intensity = (min_val / mask_sum) ** 0.5 if mask_sum > 0 else 0
                # Чем темнее, тем выше confidence
                conf_dark = max(0.0, 1.0 - mean_intensity / 128.0)
                candidates.append((conf_dark, search_left + mloc[0], "darkest_region"))
        except cv2.error:
            pass

    # Fallback: старый edge-метод
    if band_edges.shape[0] >= p_h and band_edges.shape[1] >= p_w:
        try:
            res_edge = cv2.matchTemplate(
                band_edges, piece_edges, cv2.TM_CCOEFF_NORMED
            )
            _, eval_, _, eloc = cv2.minMaxLoc(res_edge)
            candidates.append((float(eval_), search_left + eloc[0], "edge_ccoeff"))
        except cv2.error:
            pass

    if not candidates:
        # Полный фолбэк
        result = cv2.matchTemplate(bg_edges, piece_edges, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        hole_x = max_loc[0]
        confidence = float(max_val)
        method = "template_full_fallback"
    else:
        # Берём самый уверенный, игнорируя mask_ccoeff (он нерелевантный
        # для тёмных дырок). Инвертированный + darkest_region — основные.
        candidates.sort(key=lambda t: -t[0])
        logger.info("solver candidates:")
        for c, hx, m in candidates:
            logger.info("  method=%s hole_x=%d conf=%.3f", m, hx, c)
        # Предпочитаем darkest_region и mask_ccoeff_inverted (они сильнее для Geetest)
        preferred = [c for c in candidates if c[2] in ("darkest_region", "mask_ccoeff_inverted")]
        chosen = preferred[0] if preferred else candidates[0]
        confidence, hole_x, method = chosen

    dx = int(hole_x - piece_x_on_bg)
    if dx < 0:
        dx = 0
    logger.info(
        "slider solver: method=%s hole_x=%d piece_x_on_bg=%d dx=%d conf=%.3f band_y=[%d..%d]",
        method,
        hole_x,
        piece_x_on_bg,
        dx,
        confidence,
        band_top,
        band_bot,
    )

    debug_path = None
    if debug_dir is not None:
        debug_dir.mkdir(parents=True, exist_ok=True)
        annotated = bg.copy()
        # зелёный прямоугольник — предсказанная дырка
        cv2.rectangle(
            annotated,
            (hole_x, band_top),
            (hole_x + p_w, band_bot),
            (0, 255, 0),
            2,
        )
        # синий — начальная позиция пэзла
        cv2.rectangle(
            annotated,
            (piece_x_on_bg, piece_y_on_bg),
            (piece_x_on_bg + p_w, piece_y_on_bg + p_h),
            (255, 0, 0),
            1,
        )
        debug_path = str(debug_dir / "captcha_solution.png")
        cv2.imwrite(debug_path, annotated)
        cv2.imwrite(str(debug_dir / "captcha_bg.png"), bg)
        cv2.imwrite(str(debug_dir / "captcha_piece.png"), piece)
        cv2.imwrite(str(debug_dir / "captcha_bg_edges.png"), bg_edges)
        cv2.imwrite(str(debug_dir / "captcha_piece_edges.png"), piece_edges)

    return CaptchaSolution(
        dx_natural=dx, confidence=confidence, method=method, debug_path=debug_path
    )


def to_dom_dx(dx_natural: int, natural_width: int, dom_width: int) -> int:
    """Пересчитать dx из натуральных пикселей в DOM-пиксели."""
    if natural_width <= 0:
        return dx_natural
    return int(round(dx_natural * dom_width / natural_width))
