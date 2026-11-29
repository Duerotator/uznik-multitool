"""Tuberg: транспорт миниаппа giveaway (TMA) — полный цикл участия.

Повторяет протокол _local/tuberg_js/giveaway.js:
  POST {origin}/miniapp/api/giveaway/{state|join|pass|captcha|answer}
  headers: Authorization: tma <initData>, Content-Type: application/json
  envelope: {ok, data, error:{code}}; HTTP 429 -> повтор с data.retry_after.

Тяжёлые задачи решаем локально: PoW (tuberg_pow) и капчу (tuberg_captcha).
Никакой внешней сети, кроме самого миниаппа.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import random
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from modules.tuberg_captcha import CaptchaSolution, solve_captcha_from_urls_payload
from modules.tuberg_pow import PowSolution, solve_pow

API_PATH = "/miniapp/api/giveaway/"
REQUEST_TIMEOUT = 15.0
RATE_RETRY_MAX = 20
BUSY_RETRY_MAX = 3
CAPTCHA_ATTEMPTS = 3


class TubergError(RuntimeError):
    """Общая ошибка протокола tuberg."""


class TubergLocked(TubergError):
    def __init__(self, code: str, locked_until: int | None = None):
        super().__init__(f"locked: {code}")
        self.code = code
        self.locked_until = locked_until


# ── Фингерпринт ──────────────────────────────────────────────────────────────
# fp.js collect(): ua, platform, lang, tz, screen, cores, memory, touch,
# canvas, webgl, fonts (+ x_* замеры). Генерируем стабильный на аккаунт набор.

_ANDROID_UAS = (
    "Mozilla/5.0 (Linux; Android 13; M2101K6G) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.6367.82 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 14; SM-A536B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.6422.113 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 13; 2201117TY) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.6312.118 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.6478.96 Mobile Safari/537.36",
)

_SCREENS = ("1080x2400x24x2.625", "1080x2340x24x2.75", "1440x3200x24x3.0", "720x1600x24x2.0")
_TZS = ("Europe/Moscow/-180", "Europe/Kyiv/-180", "Europe/Minsk/-180", "Asia/Almaty/-300")


def _hex_hash(seed: str, salt: str, n: int = 16) -> str:
    return hashlib.sha256(f"{seed}|{salt}".encode("utf-8")).hexdigest()[:n]


def build_fingerprint(seed: str) -> dict[str, Any]:
    """Детерминированный fp-словарь на аккаунт (одинаковый при повторах)."""
    rng = random.Random(seed)
    screen = rng.choice(_SCREENS)
    w, h, depth, dpr = screen.split("x")
    return {
        "ua": rng.choice(_ANDROID_UAS),
        "platform": "Android",
        "lang": "ru-RU,ru",
        "tz": rng.choice(_TZS),
        "screen": screen,
        "cores": rng.choice((4, 6, 8)),
        "memory": rng.choice((4, 6, 8)),
        "touch": 5,
        "canvas": _hex_hash(seed, "canvas"),
        "webgl": _hex_hash(seed, "webgl", 32),
        "fonts": _hex_hash(seed, "fonts"),
        "x_avail": f"{int(int(w) * 0.94)}x{int(int(h) * 0.87)}",
        "x_intl": "ru|gregorian|latn|h23",
        "x_prefs": rng.choice(("10", "00")),
        "x_voices": str(rng.choice((0, 12, 18))),
    }


# ── Клиент ───────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class PassJob:
    token: str
    bits: int
    sol: str
    elapsed_ms: int
    attempts: int


@dataclass(frozen=True)
class TubergEnv:
    status: int
    ok: bool
    data: dict[str, Any] = field(default_factory=dict)
    error: dict[str, Any] = field(default_factory=dict)

    @property
    def error_code(self) -> str:
        return str(self.error.get("code") or "")


def origin_of(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


class TubergClient:
    """HTTP-клиент миниаппа. origin — сайт миниаппа, init_data — tgWebAppData."""

    def __init__(
        self,
        origin: str,
        init_data: str,
        *,
        gid: str,
        fp: dict[str, Any] | None = None,
        http: httpx.AsyncClient | None = None,
    ):
        self.origin = origin.rstrip("/")
        self.init_data = init_data
        self.gid = str(gid)
        self.fp = fp or {}
        self._http = http
        self._owns_http = http is None

    async def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=REQUEST_TIMEOUT)
        return self._http

    async def aclose(self) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None

    async def _post_once(self, http: httpx.AsyncClient, name: str, body: dict) -> TubergEnv:
        resp = await http.post(
            f"{self.origin}{API_PATH}{name}",
            headers={"Authorization": f"tma {self.init_data}", "Content-Type": "application/json"},
            json=body,
        )
        try:
            env = resp.json()
        except ValueError:
            env = None
        if not isinstance(env, dict):
            raise TubergError(f"bad reply {resp.status_code} from {name}")
        data = env.get("data") if isinstance(env.get("data"), dict) else {}
        error = env.get("error") if isinstance(env.get("error"), dict) else {}
        return TubergEnv(status=resp.status_code, ok=bool(env.get("ok")), data=data, error=error)

    async def post(self, name: str, body: dict) -> TubergEnv:
        """POST с ретраями 429 (как post() в giveaway.js)."""
        http = await self._client()
        for attempt in range(1, RATE_RETRY_MAX + 1):
            env = await self._post_once(http, name, body)
            if env.status != 429:
                return env
            retry_after = 1.0
            raw = env.data.get("retry_after")
            if isinstance(raw, (int, float)) and raw > 0:
                retry_after = min(max(float(raw), 0.5), 5.0)
            await asyncio.sleep(retry_after)
        raise TubergError(f"rate limited: {name}")

    # ── эндпоинты ──
    async def state(self) -> dict[str, Any]:
        env = await self.post("state", {"gid": self.gid})
        if not env.ok or not env.data:
            raise TubergError(f"state failed: {env.error_code or env.status}")
        return env.data

    async def fetch_pass(self) -> PassJob | None:
        """pass+bits -> локальный PoW. None — сервер не дал задачу."""
        env = await self.post("pass", {"gid": self.gid, "fp": self.fp})
        d = env.data if env.ok else {}
        token = str(d.get("pass") or "")
        if not token:
            return None
        bits = int(d.get("bits") or 0)
        started = time.monotonic()
        sol: PowSolution | None = await solve_pow(token, bits)
        if sol is None:
            return None
        return PassJob(token=token, bits=bits, sol=sol.sol,
                       elapsed_ms=int((time.monotonic() - started) * 1000), attempts=sol.attempts)

    async def join(self, *, pay: str = "", job: PassJob | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"gid": self.gid, "fp": self.fp}
        if pay:
            body["pay"] = pay
        dx: dict[str, Any] = {"vis": "visible"}
        if job is not None:
            body["pass"] = job.token
            body["sol"] = job.sol
            dx["powms"] = f"{job.elapsed_ms}|{job.attempts}"
        body["dx"] = dx
        env = await self.post("join", body)
        if not env.ok:
            code = env.error_code
            if code in {"locked", "rate"}:
                raise TubergLocked(code, env.data.get("locked_until"))
            raise TubergError(f"join failed: {code or env.status}")
        return env.data

    async def captcha(self) -> dict[str, Any]:
        env = await self.post("captcha", {"gid": self.gid})
        if not env.ok or not env.data.get("challenge_id"):
            code = env.error_code
            if code in {"locked", "rate"}:
                raise TubergLocked(code, env.data.get("locked_until"))
            raise TubergError(f"captcha refused: {code or env.status}")
        return env.data

    async def answer(self, challenge_id: str, choice: str) -> dict[str, Any]:
        env = await self.post("answer", {"gid": self.gid, "challenge_id": challenge_id, "choice": choice})
        if not env.ok:
            raise TubergError(f"answer failed: {env.error_code or env.status}")
        return env.data

    async def daily(self) -> dict[str, Any]:
        """Жетон дня: POST daily {gid} (как takeDaily в giveaway.js).

        busy -> короткий ретрай; locked/rate -> TubergLocked;
        прочие ошибки -> {"ok": False, "status": code}.
        """
        for _ in range(3):
            env = await self.post("daily", {"gid": self.gid})
            if env.ok:
                return env.data
            code = env.error_code
            if code == "busy":
                await asyncio.sleep(1.0)
                continue
            if code in {"locked", "rate"}:
                raise TubergLocked(code, env.data.get("locked_until"))
            return {"ok": False, "status": code or str(env.status)}
        return {"ok": False, "status": "busy"}

    async def _fetch_image(self, src: str) -> bytes:
        if src.startswith("data:"):
            _, _, b64 = src.partition(",")
            return base64.b64decode(b64)
        http = await self._client()
        resp = await http.get(src)
        resp.raise_for_status()
        return resp.content

    # ── полный цикл ──
    async def participate(
        self,
        *,
        pay: str = "",
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """state -> pass(PoW) -> join -> капча (если спросят) -> join.

        Возвращает финальный data ответа join (status joined/already/...).
        Бросает TubergLocked/TubergError; conditions_failed возвращается как data.
        """
        def emit(kind: str, payload: dict[str, Any]) -> None:
            if on_event is not None:
                on_event(kind, payload)

        data = await self.state()
        me = data.get("me") or {}
        if me.get("participant"):
            emit("already", {})
            return {"status": "already", "state": data}

        repassed = False
        for join_attempt in range(BUSY_RETRY_MAX + 1):
            job = await self.fetch_pass()
            if job is not None:
                emit("pow", {"bits": job.bits, "ms": job.elapsed_ms})
            try:
                d = await self.join(pay=pay, job=job)
            except TubergError as exc:
                if "pass" in str(exc) and not repassed:
                    repassed = True
                    continue
                raise
            status = str(d.get("status") or "")
            if status == "busy" and "pass" not in d and join_attempt < BUSY_RETRY_MAX:
                await asyncio.sleep(1.0 + random.random())
                continue
            if status in {"joined", "already"}:
                emit("joined", {"ticket": d.get("ticket") or {}})
                return {"status": status, "join": d}
            if status == "need_captcha":
                solved = await self._solve_captcha_flow(emit)
                if not solved:
                    return {"status": "captcha_unsolved"}
                continue
            return {"status": status or "unknown", "join": d}
        return {"status": "busy_gave_up"}

    async def _solve_captcha_flow(self, emit: Callable[[str, dict[str, Any]], None]) -> bool:
        for _ in range(CAPTCHA_ATTEMPTS):
            challenge = await self.captcha()
            payload = dict(challenge)
            payload["image"] = await self._fetch_image(str(challenge.get("image") or ""))
            payload["hints"] = [await self._fetch_image(str(h)) for h in (challenge.get("hints") or [])]
            solution: CaptchaSolution = await asyncio.to_thread(
                solve_captcha_from_urls_payload, payload, lambda b: b
            )
            if not solution.ok:
                emit("captcha_low_confidence", {"scores": solution.scores})
            shown = time.monotonic()
            choice = solution.answer + f";{int((time.monotonic() - shown) * 1000) + 900}"
            result = await self.answer(str(challenge["challenge_id"]), choice)
            res = str(result.get("result") or "")
            emit("captcha", {"result": res, "scores": solution.scores})
            if res == "passed":
                return True
            if res in {"wrong", "expired"}:
                continue
            if res == "locked":
                raise TubergLocked("locked", result.get("locked_until"))
            raise TubergError(f"captcha result: {res or 'unknown'}")
        return False


async def fetch_init_data(
    account_client: Any,
    *,
    bot: str,
    short_name: str,
    start_param: str = "",
    peer: str | None = None,
) -> dict[str, str]:
    """Получает initData через MTProto (RequestAppWebView) у аккаунта-клиента.

    Возвращает {url, init_data, start_param, base_url} из core.telegram_client.
    """
    info = await account_client.request_bot_app_webview(bot, short_name, start_param, peer=peer)
    if not info.get("init_data"):
        raise TubergError("webview url has no tgWebAppData")
    return info


_VALUE_GID_RE = re.compile(r"^(?:gw-|gr)?(\d{1,12})$")
_GID_SEARCH_RE = re.compile(r"(?:[?&]gid=|[?&]g=|start_gw-|gw-|gr)(\d{1,12})")


def extract_gid(source: str) -> str:
    """gid из ссылки: t.me/bot/app?startapp=gw-123|gr161, ?gid=123, ?g=161, /start_gw-123."""
    raw = str(source or "")
    m = _VALUE_GID_RE.match(raw.strip())
    if m:
        return m.group(1)
    parsed = urllib.parse.urlparse(raw)
    values: list[str] = []
    for table in (urllib.parse.parse_qs(parsed.query), urllib.parse.parse_qs(parsed.fragment)):
        for key in ("startapp", "startattach", "tgWebAppStartParam", "gid", "g"):
            values.extend(table.get(key) or [])
    for value in values:
        m = _VALUE_GID_RE.match(value.strip())
        if m:
            return m.group(1)
    m = _GID_SEARCH_RE.search(raw)
    if m:
        return m.group(1)
    raise TubergError(f"cannot extract gid from: {source!r}")