import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parents[2] / 'app', _Path(__file__).resolve().parent):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
"""Синтетические тесты капча-решателя tuberg: поле с "подарками", кропы-подсказки."""
import random
import unittest

import cv2
import numpy as np

from modules.tuberg_captcha import CaptchaSolution, decode_image, find_gift, solve_captcha


def _make_gift(rng: random.Random, w: int, h: int) -> np.ndarray:
    """Псевдо-подарок: цветная коробка с лентой и узором, BGR."""
    base = np.full((h, w, 3), 0, dtype=np.uint8)
    color = tuple(int(rng.randint(60, 255)) for _ in range(3))
    base[:, :] = color
    cx = w // 2
    base[:, max(cx - 3, 0):cx + 3] = (int(color[0] * 0.4), int(color[1] * 0.4), 255)
    cy = h // 3
    base[max(cy - 3, 0):cy + 3, :] = (int(color[0] * 0.4), int(color[1] * 0.4), 255)
    for _ in range(4):
        x, y, r = rng.randint(4, w - 5), rng.randint(4, h - 5), rng.randint(2, 5)
        cv2.circle(base, (x, y), r, (255, 255, 255), -1)
    return base


def _make_field(rng: random.Random, gifts: list[np.ndarray], positions: list[tuple[int, int]], w: int = 450, h: int = 360) -> np.ndarray:
    """Фон-градиент + шум, сверху раскладываем подарки."""
    grad = np.linspace(40, 90, h, dtype=np.uint8).reshape(h, 1)
    field = cv2.merge([np.repeat(grad, w, axis=1)] * 3)
    noise = np.random.default_rng(rng.randint(0, 2**31 - 1)).integers(0, 15, size=(h, w, 3), dtype=np.uint8)
    field = cv2.add(field, noise)
    for g, (x, y) in zip(gifts, positions):
        gh, gw = g.shape[:2]
        field[y:y + gh, x:x + gw] = g
    ok, buf = cv2.imencode(".png", field)
    assert ok
    return buf.tobytes()


class TubergCaptchaTests(unittest.TestCase):
    def test_decode_roundtrip(self):
        rng = random.Random(1)
        img = _make_gift(rng, 40, 56)
        ok, buf = cv2.imencode(".png", img)
        self.assertTrue(ok)
        dec = decode_image(buf.tobytes())
        self.assertEqual(dec.shape[:2], (56, 40))

    def test_find_gift_exact_scale(self):
        rng = random.Random(2)
        gift = _make_gift(rng, 48, 64)
        pos = (100, 120)
        field_png = _make_field(rng, [gift], [pos])
        field = decode_image(field_png)
        m = find_gift(field, gift)
        self.assertGreaterEqual(m.score, 0.9, f"score={m.score}")
        self.assertAlmostEqual(m.x, pos[0] + 24, delta=3)
        self.assertAlmostEqual(m.y, pos[1] + 32, delta=3)

    def test_solve_captcha_scaled_hints_order(self):
        """Подсказки в 0.7x и 1.3x от поля — решатель находит все три по порядку."""
        rng = random.Random(3)
        gifts = [_make_gift(rng, 48, 64) for _ in range(3)]
        positions = [(30, 40), (200, 150), (330, 60)]
        field_png = _make_field(rng, gifts, positions)
        hint_pngs = []
        for g, scale in zip(gifts, (0.7, 1.3, 1.0)):
            gh, gw = g.shape[:2]
            hs = cv2.resize(g, (int(gw * scale), int(gh * scale)), interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".png", hs)
            self.assertTrue(ok)
            hint_pngs.append(buf.tobytes())
        sol = solve_captcha(field_png, hint_pngs, field_w=450, field_h=360)
        self.assertTrue(sol.ok, f"scores={sol.scores}")
        for (tx, ty), (px, py), sc in zip(sol.taps, positions, sol.scores):
            self.assertGreaterEqual(sc, 0.5)
            self.assertAlmostEqual(tx, px + 24, delta=8, msg=f"tap x {tx} vs {px + 24}")
            self.assertAlmostEqual(ty, py + 32, delta=8, msg=f"tap y {ty} vs {py + 32}")

    def test_answer_format(self):
        s = CaptchaSolution(taps=[(10.25, 20.5), (30.0, 40.0), (50.4, 60.9)], scores=[0.9] * 3, ok=True)
        self.assertEqual(s.answer, "10.3,20.5;30,40;50.4,60.9")


if __name__ == "__main__":
    unittest.main()