import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parents[2] / 'app', _Path(__file__).resolve().parent):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
"""Транспорт tuberg: полный цикл participate() против фейкового сервера."""
import asyncio
import base64
import json
import unittest

import cv2
import httpx
import numpy as np

from modules.tuberg_transport import (
    TubergClient,
    build_fingerprint,
    extract_gid,
    origin_of,
)


def _png_uri(img) -> str:
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return "data:image/png;base64," + base64.b64encode(buf.tobytes()).decode("ascii")


def _make_captcha_payload():
    rng = np.random.default_rng(7)
    field = np.full((120, 160, 3), 240, dtype=np.uint8)
    field += rng.integers(0, 12, size=field.shape, dtype=np.uint8)
    centers = [(40, 40), (80, 70), (120, 30)]
    hints = []
    for cx, cy in centers:
        tile = np.full((24, 24, 3), 30, dtype=np.uint8)
        field[cy - 12:cy + 12, cx - 12:cx + 12] = tile
        hints.append(_png_uri(tile))
    return {
        "challenge_id": "ch1",
        "image": _png_uri(field),
        "hints": hints,
        "field_w": 450,
        "field_h": 360,
    }


class FakeServer:
    """Мини-сервер протокола: join -> need_captcha -> passed -> joined."""

    def __init__(self):
        self.captcha = _make_captcha_payload()
        self.join_calls = 0
        self.answer_calls = 0
        self.auth_seen = None
        self.pow_seen = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.auth_seen = request.headers.get("Authorization")
        name = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content or b"{}")
        if name == "state":
            return httpx.Response(200, json={"ok": 1, "data": {"status": "active", "me": {"participant": False}}})
        if name == "pass":
            return httpx.Response(200, json={"ok": 1, "data": {"pass": "tok123", "bits": 8}})
        if name == "join":
            self.join_calls += 1
            if body.get("sol"):
                self.pow_seen = (body.get("pass"), body.get("sol"))
            if self.join_calls == 1:
                return httpx.Response(200, json={"ok": 1, "data": {"status": "need_captcha"}})
            return httpx.Response(200, json={"ok": 1, "data": {"status": "joined", "ticket": {"no": 42}}})
        if name == "captcha":
            return httpx.Response(200, json={"ok": 1, "data": dict(self.captcha)})
        if name == "answer":
            self.answer_calls += 1
            return httpx.Response(200, json={"ok": 1, "data": {"result": "passed"}})
        return httpx.Response(404, json={"ok": 0, "error": {"code": "nope"}})


class TubergTransportTests(unittest.TestCase):
    def test_full_participate_flow(self):
        server = FakeServer()
        transport = httpx.MockTransport(server.handler)
        client = TubergClient(
            "https://gw.example.com", "init-data-abc", gid="77",
            fp=build_fingerprint("acc-1"), http=httpx.AsyncClient(transport=transport),
        )
        events = []

        async def run():
            return await client.participate(on_event=lambda k, p: events.append((k, p)))

        out = asyncio.new_event_loop().run_until_complete(run())
        self.assertEqual(server.auth_seen, "tma init-data-abc")
        self.assertEqual(server.join_calls, 2)
        self.assertEqual(server.answer_calls, 1)
        self.assertIsNotNone(server.pow_seen)
        token, sol = server.pow_seen
        self.assertEqual(token, "tok123")
        self.assertTrue(len(sol) >= 2)
        self.assertEqual(out["status"], "joined")
        self.assertEqual(out["join"]["ticket"]["no"], 42)
        kinds = [k for k, _ in events]
        self.assertIn("pow", kinds)
        self.assertIn("captcha", kinds)
        self.assertIn("joined", kinds)

    def test_extract_gid_and_origin(self):
        self.assertEqual(extract_gid("https://t.me/tuberg_bot?startapp=gw-123"), "123")
        self.assertEqual(extract_gid("https://x.tu/miniapp?gid=55"), "55")
        self.assertEqual(extract_gid("https://t.me/tuberg_bot/app?startapp=start_gw-9"), "9")
        self.assertEqual(origin_of("https://gw.example.com/miniapp/index"), "https://gw.example.com")

    def test_fingerprint_stable(self):
        a = build_fingerprint("acc-7")
        b = build_fingerprint("acc-7")
        c = build_fingerprint("acc-8")
        self.assertEqual(a, b)
        self.assertNotEqual(a["canvas"], c["canvas"])
        for key in ("ua", "platform", "lang", "tz", "screen", "cores", "memory", "touch", "canvas", "webgl", "fonts"):
            self.assertIn(key, a)


if __name__ == "__main__":
    unittest.main()