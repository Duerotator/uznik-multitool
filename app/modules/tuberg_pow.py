"""Tuberg: локальное решение PoW-задачи (proof of work) для join.

Сервер выдаёт pass и bits; клиент должен найти nonce n такой, что
sha256(f"{pass}:{n}") имеет не менее bits ведущих нулевых битов.
Ровно то же делает браузер (fp.js solve), лимит попыток 1 << (bits + 8).

Только локальные вычисления: никакой сети, никаких внешних сервисов.
"""
from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass
from typing import Callable

# Серверные биты ограничены разумным диапазоном; сверху защищаемся от мусора.
MIN_BITS = 0
MAX_BITS = 28


@dataclass(frozen=True)
class PowSolution:
    token: str
    bits: int
    sol: str          # nonce строкой, как его ждёт сервер (поле sol)
    attempts: int     # сколько хэшей посчитали (включая удачный)
    elapsed_ms: int


def leading_zero_bits(digest: bytes) -> int:
    """Число ведущих нулевых битов дайджеста (big-endian, как zeroBits в fp.js)."""
    n = 0
    for byte in digest:
        if byte == 0:
            n += 8
            continue
        mask = 0x80
        while mask and not (byte & mask):
            n += 1
            mask >>= 1
        break
    return n


def verify(token: str, nonce: int | str, bits: int) -> bool:
    digest = hashlib.sha256(f"{token}:{nonce}".encode("utf-8")).digest()
    return leading_zero_bits(digest) >= bits


def solve_pow_sync(
    token: str,
    bits: int,
    *,
    chunk: int = 200_000,
    progress: Callable[[int], None] | None = None,
) -> PowSolution | None:
    """Ищет nonce синхронно. Возвращает None, если лимит исчерпан.

    Лимит совпадает с браузерным: 1 << min(30, bits + 8). Чанками, чтобы
    вызывающий код мог остановить нас через progress -> исключение.
    """
    if bits < MIN_BITS:
        bits = MIN_BITS
    if bits > MAX_BITS:
        raise ValueError(f"PoW bits too high: {bits}")
    limit = 1 << min(30, bits + 8)
    started = time.monotonic()
    token_bytes = token.encode("utf-8")
    attempts = 0
    n = 0
    sha = hashlib.sha256
    while n < limit:
        upper = min(n + chunk, limit)
        for i in range(n, upper):
            digest = sha(token_bytes + b":" + str(i).encode("ascii")).digest()
            if leading_zero_bits(digest) >= bits:
                return PowSolution(
                    token=token,
                    bits=bits,
                    sol=str(i),
                    attempts=attempts + 1,
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
        attempts += upper - n
        n = upper
        if progress is not None:
            progress(attempts)
    return None


async def solve_pow(token: str, bits: int) -> PowSolution | None:
    """Асинхронная обёртка: тяжёлый цикл уходит в поток, event loop свободен."""
    return await asyncio.to_thread(solve_pow_sync, token, bits)