import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parents[2] / 'app',):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
"""tuberg_service: разбор цели + регистрация провайдера в giveaway_service."""
import unittest

from modules.giveaway_service import detect_giveaway_provider, normalize_provider
from modules.tuberg_service import TubergService, parse_tuberg_target
from modules.tuberg_transport import TubergError


class TubergTargetTests(unittest.TestCase):
    def test_parse_startapp_gw(self):
        tgt = parse_tuberg_target("https://t.me/tuberg_bot/giveaway?startapp=gw-161")
        self.assertEqual(("tuberg_bot", "giveaway", "gw-161", "161"), (tgt.bot, tgt.short_name, tgt.start_param, tgt.gid))

    def test_parse_startapp_gr_and_bare(self):
        self.assertEqual("77", parse_tuberg_target("t.me/bot/app?startapp=gr77").gid)
        self.assertEqual("77", parse_tuberg_target("https://t.me/bot/app?startapp=77").gid)

    def test_parse_g_query_and_fragment(self):
        self.assertEqual("161", parse_tuberg_target("https://t.me/bot/app?g=161").gid)
        self.assertEqual("99", parse_tuberg_target("https://t.me/bot/app#tgWebAppStartParam=gw-99").gid)

    def test_parse_rejects_garbage(self):
        with self.assertRaises(TubergError):
            parse_tuberg_target("https://t.me/somechannel/12345")
        with self.assertRaises(TubergError):
            parse_tuberg_target("https://t.me/botonly")

    def test_provider_registration(self):
        self.assertEqual("tuberg", normalize_provider("tuberg"))
        self.assertEqual("tuberg", normalize_provider("Tuberg"))
        detected, _ = detect_giveaway_provider("https://t.me/tuberg_bot/giveaway?startapp=gw-161")
        self.assertEqual("tuberg", detected)

    def test_service_contract(self):
        import inspect
        self.assertTrue(inspect.iscoroutinefunction(TubergService.participate))


if __name__ == "__main__":
    unittest.main()