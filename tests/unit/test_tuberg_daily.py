import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parents[2] / 'app',):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
"""tuberg: жетон дня (daily) и сбор ссылок условий из поста."""
import asyncio
import unittest

import httpx

from modules.tuberg_service import TubergService
from modules.tuberg_transport import TubergClient, TubergLocked


def _client_with(handler) -> TubergClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return TubergClient("https://app.test", "initdata", gid="2009", http=http)


class DailyTransportTests(unittest.TestCase):
    def test_daily_ok(self):
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual("/miniapp/api/giveaway/daily", request.url.path)
            self.assertEqual("tma initdata", request.headers.get("Authorization"))
            self.assertEqual('{"gid":"2009"}', request.content.decode())
            return httpx.Response(200, json={"ok": True, "data": {"tickets": 5, "chance": 12.5}})

        async def run():
            tc = _client_with(handler)
            try:
                return await tc.daily()
            finally:
                await tc.aclose()

        res = asyncio.run(run())
        self.assertEqual(5, res.get("tickets"))

    def test_daily_busy_retried(self):
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(200, json={"ok": False, "error": {"code": "busy"}})
            return httpx.Response(200, json={"ok": True, "data": {"tickets": 2}})

        async def run():
            tc = _client_with(handler)
            try:
                return await tc.daily()
            finally:
                await tc.aclose()

        self.assertEqual(2, asyncio.run(run()).get("tickets"))
        self.assertEqual(2, calls["n"])

    def test_daily_locked_raises(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"ok": False, "error": {"code": "rate"}})

        async def run():
            tc = _client_with(handler)
            try:
                await tc.daily()
            finally:
                await tc.aclose()

        with self.assertRaises(TubergLocked):
            asyncio.run(run())


class ClaimDailyTests(unittest.TestCase):
    def _svc(self):
        return TubergService.__new__(TubergService)  # без __init__: тестируем хелпер

    def test_claim_ok_note(self):
        class FakeTC:
            async def daily(self):
                return {"tickets": 7}

        note = asyncio.run(self._svc()._claim_daily(FakeTC(), {}))
        self.assertIn("забран", note)
        self.assertIn("7", note)

    def test_claim_done_in_state(self):
        class FakeTC:
            async def daily(self):  # не должен вызываться
                raise AssertionError("daily must not be called")

        data = {"state": {"me": {"daily": {"on": True, "done": True}}}}
        note = asyncio.run(self._svc()._claim_daily(FakeTC(), data))
        self.assertIn("уже забран", note)

    def test_claim_locked(self):
        class FakeTC:
            async def daily(self):
                raise TubergLocked("rate")

        note = asyncio.run(self._svc()._claim_daily(FakeTC(), {}))
        self.assertIn("заблокировано", note)

    def test_claim_no_daily_method(self):
        note = asyncio.run(self._svc()._claim_daily(object(), {}))
        self.assertEqual("", note)

    def test_claim_error_code(self):
        class FakeTC:
            async def daily(self):
                return {"ok": False, "status": "already"}

        note = asyncio.run(self._svc()._claim_daily(FakeTC(), {}))
        self.assertIn("уже забран", note)


class ConditionLinksTests(unittest.TestCase):
    def test_buttons_entities_and_text(self):
        post = {
            "buttons": [
                {"url": "https://t.me/+AbCdEf123", "web_app_url": "https://x.test/a"},
                {"url": "https://t.me/publicchan"},
            ],
            "entities": [{"type": "text_link", "url": "https://t.me/fromtext"}],
            "text": "Подпишись https://t.me/bare_link и https://t.me/+Secret99.",
        }
        links = TubergService._condition_links(post)
        self.assertIn("https://t.me/+AbCdEf123", links)
        self.assertIn("https://t.me/publicchan", links)
        self.assertIn("https://t.me/fromtext", links)
        self.assertIn("https://t.me/bare_link", links)
        self.assertIn("https://t.me/+Secret99", links[-1].rstrip("."))

    def test_empty_post(self):
        self.assertEqual([], TubergService._condition_links({}))


if __name__ == "__main__":
    unittest.main()