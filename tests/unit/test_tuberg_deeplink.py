import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parents[2] / 'app',):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import unittest

from modules.tuberg_service import parse_tuberg_target
from modules.tuberg_transport import TubergError, extract_gid


class TubergDeepLinkTests(unittest.TestCase):
    def test_user_deep_link(self):
        t = parse_tuberg_target("https://t.me/tuberg_game?start=gw_2009_yyybqn")
        self.assertEqual(t.bot, "tuberg_game")
        self.assertEqual(t.short_name, "")
        self.assertEqual(t.mode, "deep")
        self.assertEqual(t.start_param, "gw_2009_yyybqn")

    def test_app_link_still_works(self):
        t = parse_tuberg_target("https://t.me/tubergbot/giveaway?startapp=gw-161")
        self.assertEqual(t.mode, "app")
        self.assertEqual(t.bot, "tubergbot")
        self.assertEqual(t.short_name, "giveaway")
        self.assertEqual(t.gid, "161")

    def test_button_gid_extraction(self):
        self.assertEqual(extract_gid("https://app.tuberg.dev/miniapp/giveaway.html?g=2009"), "2009")

    def test_garbage_rejected(self):
        with self.assertRaises(TubergError):
            parse_tuberg_target("https://example.com/x")


if __name__ == "__main__":
    unittest.main()