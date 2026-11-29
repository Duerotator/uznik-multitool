import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parents[2] / 'app', _Path(__file__).resolve().parent):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
"""Юнит-тесты локального PoW-решателя tuberg (без сети)."""

import hashlib
import unittest

from modules.tuberg_pow import (
    PowSolution,
    leading_zero_bits,
    solve_pow,
    solve_pow_sync,
    verify,
)


class LeadingZeroBitsTests(unittest.TestCase):
    def test_known_values(self) -> None:
        self.assertEqual(leading_zero_bits(b"\x00\x00\x00"), 24)
        self.assertEqual(leading_zero_bits(b"\x00\x0f"), 12)
        self.assertEqual(leading_zero_bits(b"\x0f"), 4)
        self.assertEqual(leading_zero_bits(b"\xff"), 0)
        self.assertEqual(leading_zero_bits(b"\x80"), 0)
        self.assertEqual(leading_zero_bits(b"\x40"), 1)
        self.assertEqual(leading_zero_bits(b"\x01"), 7)
        self.assertEqual(leading_zero_bits(b""), 0)


class SolvePowTests(unittest.TestCase):
    def test_trivial_bits_zero(self) -> None:
        res = solve_pow_sync("token-a", 0)
        self.assertIsInstance(res, PowSolution)
        self.assertEqual(res.sol, "0")
        self.assertTrue(verify("token-a", res.sol, 0))

    def test_roundtrip_12_bits(self) -> None:
        res = solve_pow_sync("gw-test-token", 12)
        self.assertIsNotNone(res)
        self.assertGreaterEqual(res.attempts, 1)
        self.assertGreaterEqual(res.elapsed_ms, 0)
        self.assertTrue(verify("gw-test-token", res.sol, 12))
        digest = hashlib.sha256(f"gw-test-token:{res.sol}".encode()).digest()
        self.assertGreaterEqual(leading_zero_bits(digest), 12)

    def test_string_format_matches_browser(self) -> None:
        # fp.js считает sha256(token + ':' + n) — проверяем ровно эту строку.
        res = solve_pow_sync("fmt-check", 8)
        self.assertIsNotNone(res)
        expected = hashlib.sha256(b"fmt-check:" + res.sol.encode("ascii")).digest()
        self.assertGreaterEqual(leading_zero_bits(expected), 8)

    def test_verify_rejects_wrong_nonce(self) -> None:
        # 32 бита случайный nonce не даст — verify обязан отклонить.
        self.assertFalse(verify("token", "definitely-not-a-valid-nonce-xyz", 32))

    def test_bits_over_limit_raises(self) -> None:
        with self.assertRaises(ValueError):
            solve_pow_sync("token", 40)


class SolvePowAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_wrapper(self) -> None:
        res = await solve_pow("async-token", 10)
        self.assertIsNotNone(res)
        self.assertTrue(verify("async-token", res.sol, 10))


if __name__ == "__main__":
    unittest.main()