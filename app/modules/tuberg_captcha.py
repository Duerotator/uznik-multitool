"""Tuberg: локальное решение графической капчи giveaway (клик по подаркам по порядку).

Сервер (giveaway_mode/captcha.py) отдаёт:
  image    — картинка поля (по умолчанию 450x360, но присылаем field_w/field_h),
  hints    — 3 маленьких изображения-подсказки (подарки в порядке нажатия),
  field_w, field_h — система координат для ответа.

Стратегия: для каждой подсказки — multi-scale template matching (cv2.matchTemplate).
Подарок на поле может быть отрендерен в другом масштабе, чем в подсказке, поэтому
перебираем геометрическую сетку масштабов и берём лучший NCC-скор. Если у подсказки
есть альфа-канал (PNG), используем маскированный TM_SQDIFF по видимой области.

Координаты ответа — центры найденных окон, пересчитанные в систему field_w x field_h.
Формат ответа серверу (собирает транспорт): "x1,y1;x2,y2;x3,y3;<мс>".
Округление как Math.round в браузере (half-up), одна десятая пикселя.
"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass, field

import cv2
import numpy as np

# Порог NCC/нормированного SQDIFF-скора, ниже которого совпадение считается
# ненадёжным (транспорт может перезапросить капчу вместо ответа "наугад").
CONFIDENCE_THRESHOLD = 0.50
# Допуск при синтетической самопроверке стенда, px.
BENCH_TOLERANCE_PX = 8.0


@dataclass
class CaptchaMatch:
    x: float
    y: float
    score: float
    scale: float


@dataclass
class CaptchaSolution:
    taps: list[tuple[float, float]] = field(default_factory=list)
    scores: list[float] = field(default_factory=list)
    ok: bool = False

    @staticmethod
    def _fmt(v: float) -> str:
        r = math.floor(v * 10.0 + 0.5) / 10.0  # Math.round: half-up
        s = f"{r:.1f}".rstrip("0").rstrip(".")
        return s if s else "0"

    @property
    def answer(self) -> str:
        return ";".join(f"{self._fmt(x)},{self._fmt(y)}" for x, y in self.taps)


def decode_image(data: bytes) -> np.ndarray:
    """Декодирует PNG/JPEG/WebP; 4-канальные возвращаем как есть (альфа нужна маске)."""
    buf = np.frombuffer(data, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError("captcha image decode failed")
    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    return img


def _split_alpha(img: np.ndarray) -> tuple[np.ndarray, np.ndarray | None]:
    if img.ndim == 3 and img.shape[2] == 4:
        bgr = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
        alpha = img[:, :, 3]
        return bgr, alpha
    return img, None


def _score_map(field_bgr: np.ndarray, hint_bgr: np.ndarray, alpha: np.ndarray | None) -> np.ndarray:
    if alpha is not None:
        mask = cv2.merge([alpha, alpha, alpha])
        res = cv2.matchTemplate(field_bgr, hint_bgr, cv2.TM_SQDIFF, mask=mask)
        # Нормируем сумму квадратов разностей на площадь и динамический диапазон.
        area = max(float(cv2.countNonZero(alpha)), 1.0) * 3.0
        norm = res / (area * 255.0 * 255.0)
        return 1.0 - np.clip(norm, 0.0, 1.0)
    res = cv2.matchTemplate(field_bgr, hint_bgr, cv2.TM_CCOEFF_NORMED)
    return res


def find_gift(
    field_bgr: np.ndarray,
    hint_img: np.ndarray,
    scale_lo: float = 0.35,
    scale_hi: float = 3.0,
    steps: int = 16,
) -> CaptchaMatch:
    """Ищет подсказку на поле, перебирая масштабы; возвращает лучший центр."""
    fh, fw = field_bgr.shape[:2]
    hint_bgr, alpha = _split_alpha(hint_img)
    hh, hw = hint_bgr.shape[:2]
    best = CaptchaMatch(x=-1.0, y=-1.0, score=-1.0, scale=1.0)
    scales = np.geomspace(max(scale_lo, 1e-6), scale_hi, steps)
    for s in scales:
        nw, nh = int(round(hw * s)), int(round(hh * s))
        if nw < 8 or nh < 8 or nw > fw or nh > fh:
            continue
        resized = cv2.resize(hint_bgr, (nw, nh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
        ralpha = None
        if alpha is not None:
            ralpha = cv2.resize(alpha, (nw, nh), interpolation=cv2.INTER_NEAREST)
        try:
            res = _score_map(field_bgr, resized, ralpha)
        except cv2.error:
            continue
        _, maxv, _, maxloc = cv2.minMaxLoc(res)
        if maxv > best.score:
            best = CaptchaMatch(x=float(maxloc[0] + nw / 2), y=float(maxloc[1] + nh / 2), score=float(maxv), scale=float(s))
    return best


def _gray(img: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 and img.shape[2] >= 3 else img


def find_gift_robust(field_bgr: np.ndarray, hint_img: np.ndarray) -> CaptchaMatch:
    """Основной проход (цвет+маска) и fallback по градиентам (Canny) при слабом скоре."""
    best = find_gift(field_bgr, hint_img)
    if best.score >= CONFIDENCE_THRESHOLD:
        return best
    field_g = cv2.Canny(_gray(field_bgr), 60, 160)
    hint_g = cv2.Canny(_gray(_split_alpha(hint_img)[0]), 60, 160)
    alt = find_gift(field_g, hint_g)
    return alt if alt.score > best.score else best


def solve_captcha(
    field_bytes: bytes,
    hint_bytes_list: list[bytes],
    field_w: int | None = None,
    field_h: int | None = None,
) -> CaptchaSolution:
    """Решает капчу: три подсказки -> три точки в системе координат field_w x field_h."""
    field = decode_image(field_bytes)
    fh, fw = field.shape[:2]
    tw = float(field_w) if field_w else float(fw)
    th = float(field_h) if field_h else float(fh)
    sx, sy = tw / fw, th / fh
    taps: list[tuple[float, float]] = []
    scores: list[float] = []
    for hb in hint_bytes_list:
        hint = decode_image(hb)
        m = find_gift_robust(field, hint)
        taps.append((m.x * sx, m.y * sy))
        scores.append(m.score)
    ok = len(taps) == 3 and all(s >= CONFIDENCE_THRESHOLD for s in scores) and all(p[0] >= 0 for p in taps)
    return CaptchaSolution(taps=taps, scores=scores, ok=ok)


def solve_captcha_from_urls_payload(payload: dict, fetch) -> CaptchaSolution:
    """Собирает решение из ответа сервера captcha: {image, hints[], field_w, field_h}.

    fetch(url_or_datauri) -> bytes — колбэк транспорта (скачивание/data-URI decode).
    """
    img = fetch(payload["image"])
    hints = [fetch(h) for h in (payload.get("hints") or [])][:3]
    return solve_captcha(img, hints, payload.get("field_w"), payload.get("field_h"))