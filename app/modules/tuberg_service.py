"""Tuberg: участие в giveaway миниаппа для списка аккаунтов.

Поддерживаются две формы цели:
1) прямая ссылка на приложение: https://t.me/<bot>/<app>?startapp=gw-123
   -> RequestAppWebView (named app);
2) deep-link на бота: https://t.me/<bot>?start=<param> (web_app-кнопка в посте)
   -> при необходимости /start <param> -> пост с web_app-кнопкой ->
   RequestWebView(кнопка поста, start_param=реф) -> tgWebAppData.

Далее HTTP-протокол миниаппа (state/pass/join/captcha/answer) через
modules.tuberg_transport. В deep-режиме gid берётся из URL кнопки (?g=...),
а t.me-кнопки «Подписаться» из поста отрабатываются как условия (join_chat).
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
import time
import urllib.parse
from dataclasses import dataclass

from core.config import AppConfig
from core.models import AccountRecord
from core.results import ActionResult
from core.telegram_client import create_client
from core.ui_progress import OperationProgress
from modules.tuberg_transport import (
    TubergClient,
    TubergError,
    TubergLocked,
    build_fingerprint,
    extract_gid,
    origin_of,
)

log = logging.getLogger("tuberg")

_TME_RE = re.compile(r"t\.me/([A-Za-z][A-Za-z0-9_]{2,64})(?:/([A-Za-z][A-Za-z0-9_]{1,64}))?", re.IGNORECASE)
_START_KEYS = ("startapp", "startattach", "tgWebAppStartParam", "gid", "g")
_DEEP_START_KEYS = ("start",) + _START_KEYS
_TUBERG_HINT = "tuberg"


@dataclass(frozen=True)
class TubergTarget:
    bot: str
    short_name: str
    start_param: str
    gid: str
    source: str
    mode: str = "app"  # "app" — именованное приложение, "deep" — deep-link на бота


def parse_tuberg_target(source: str) -> TubergTarget:
    raw = str(source or "").strip()
    m = _TME_RE.search(raw)
    if not m:
        raise TubergError(
            "tuberg: нужна ссылка https://t.me/<bot>/<app>?startapp=gw-123 "
            "или https://t.me/<bot>?start=<param>"
        )
    bot = m.group(1)
    short_name = m.group(2) or ""
    if not raw.lower().startswith(("http://", "https://")):
        raw = "https://" + raw
    parsed = urllib.parse.urlparse(raw)
    qs = urllib.parse.parse_qs(parsed.query)
    segments = [s for s in parsed.path.strip("/").split("/") if s]

    if short_name:
        # Режим 1: именованное приложение бота.
        start_param = ""
        for key in _START_KEYS:
            if qs.get(key):
                start_param = str(qs[key][0])
                break
        return TubergTarget(
            bot=bot, short_name=short_name, start_param=start_param,
            gid=extract_gid(start_param or raw), source=raw, mode="app",
        )

    # Режим 2: deep-link на бота. Путь должен быть ровно <bot> — ссылки на
    # посты каналов (t.me/<channel>/<msg_id>) целью не являются.
    if len(segments) > 1:
        raise TubergError("tuberg: ссылка на пост канала не является целью tuberg")
    if segments and segments[0].lower() != bot.lower():
        raise TubergError("tuberg: не удалось разобрать ссылку")
    start_param = ""
    for key in _DEEP_START_KEYS:
        if qs.get(key):
            start_param = str(qs[key][0])
            break
    if not start_param:
        raise TubergError("tuberg: в deep-ссылке на бота нет ?start=<param>")
    return TubergTarget(bot=bot, short_name="", start_param=start_param, gid="", source=raw, mode="deep")


def _tuberg_webapp_url(message: dict) -> str:
    for btn in message.get("buttons") or []:
        wau = str(btn.get("web_app_url") or "")
        if wau:
            return wau
    return ""


def _find_tuberg_post(messages: list[dict]) -> dict | None:
    fallback: dict | None = None
    for m in messages:
        wau = _tuberg_webapp_url(m)
        if not wau:
            continue
        if _TUBERG_HINT in wau.lower():
            return m
        if fallback is None:
            fallback = m
    return fallback


class TubergService:
    """Провайдер giveaway: участвует выбранными аккаунтами в tuberg-розыгрыше."""

    def __init__(self, config: AppConfig):
        self.config = config

    async def participate(
        self,
        accounts: list[AccountRecord],
        target: str,
        *,
        extra_channels: list[str] | None = None,
        progress: OperationProgress | None = None,
        probe_account: AccountRecord | None = None,
        stop_event: asyncio.Event | None = None,
    ) -> ActionResult:
        del extra_channels  # условия (подписки) задаёт сервер миниаппа/пост бота
        enabled = [account for account in accounts if account.enabled]
        result = ActionResult()
        if not enabled or (stop_event is not None and stop_event.is_set()):
            return result

        tgt = parse_tuberg_target(target)
        log.info(
            "Tuberg[%s]: gid=%s bot=%s app=%s start_param=%r",
            tgt.mode, tgt.gid, tgt.bot, tgt.short_name, tgt.start_param,
        )

        probe = probe_account if probe_account is not None and probe_account.enabled else enabled[0]
        await self._probe_state(probe, tgt)

        sem = asyncio.Semaphore(max(1, self.config.max_concurrency or 1))

        async def worker(account: AccountRecord) -> None:
            if stop_event is not None and stop_event.is_set():
                return
            async with sem:
                if await self._polite_delay(stop_event):
                    return
                try:
                    status, message = await self._participate_one(account, tgt)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # сеть/прокси/библиотека
                    status, message = "error", str(exc)
                if status in ("ok", "already"):
                    result.add_ok(account.id)
                    if progress is not None:
                        progress.mark_ok(account.id)
                    log.info("%s: tuberg %s", account.id, message)
                else:
                    result.add_error(account.id, message)
                    if progress is not None:
                        progress.mark_error(account.id, message)
                    log.warning("%s: tuberg %s -> %s", account.id, status, message)

        await asyncio.gather(*(worker(account) for account in enabled))
        return result

    async def _probe_state(self, account: AccountRecord, tgt: TubergTarget) -> None:
        """Логируем состояние розыгрыша первым аккаунтом; ошибка не останавливает остальных."""
        try:
            async with create_client(self.config, account) as client:
                web, gid = await self._open_webview(client, tgt)
            init_data = str(web.get("init_data") or "")
            if not init_data:
                raise TubergError("webview без tgWebAppData")
            tc = TubergClient(origin_of(web["url"]), init_data, gid=gid)
            try:
                data = await tc.state()
            finally:
                await tc.aclose()
            info = data.get("giveaway") or {}
            log.info(
                "Tuberg state: status=%s title=%r conditions=%s",
                data.get("status"), info.get("title"), len(data.get("conditions") or []),
            )
        except Exception as exc:
            log.warning("Tuberg probe (%s) failed: %s", account.id, exc)

    async def _ensure_bot_post(self, client, tgt: TubergTarget) -> dict:
        """История бота -> пост с web_app-кнопкой; при отсутствии шлём /start и ждём."""
        for attempt in range(3):
            if attempt == 0 and tgt.start_param:
                # Реф: каждый аккаунт гарантированно проходит по своей реф-ссылке.
                await client.send_message(tgt.bot, f"/start {tgt.start_param}".strip())
            hist = await client.get_chat_history(tgt.bot, limit=25)
            post = _find_tuberg_post(hist)
            if post is not None:
                return post
            await asyncio.sleep(4.0)
        raise TubergError("бот не прислал пост с web_app-кнопкой миниаппа")

    @staticmethod
    def _condition_links(post: dict) -> list[str]:
        """t.me-ссылки условий: кнопки + entities(text_link) + голые URL из текста."""
        links: list[str] = []
        for btn in post.get("buttons") or []:
            u = str(btn.get("url") or "").strip()
            if u:
                links.append(u)
        for ent in post.get("entities") or []:
            u = str(ent.get("url") or "").strip()
            if u:
                links.append(u)
        text = str(post.get("text") or "")
        links.extend(
            m.rstrip(".,;)")
            for m in re.findall(r"(?:https?://)?t\.me/\S+", text, re.IGNORECASE)
        )
        return links

    async def _join_condition_channels(self, client, post: dict, bot: str) -> None:
        """Подписки на условия из поста бота (кнопки и ссылки в тексте)."""
        seen: set[str] = set()
        for u in self._condition_links(post):
            u = str(u).strip()
            if not u or "t.me/" not in u.lower():
                continue
            if re.search(rf"t\.me/{re.escape(bot)}(?:[/?#]|$)", u, re.IGNORECASE):
                continue
            key = u.rstrip("/").lower()
            if key in seen:
                continue
            seen.add(key)
            try:
                await client.join_chat(u)
                log.info("tuberg: joined condition %s", u)
            except Exception as exc:
                low = str(exc).lower()
                if "participant" in low or "already" in low:
                    continue
                log.warning("tuberg: join %s failed: %s", u, exc)
            await asyncio.sleep(1.0)

    async def _open_webview(self, client, tgt: TubergTarget, post: dict | None = None) -> tuple[dict, str]:
        if tgt.mode == "app":
            web = await client.request_bot_app_webview(tgt.bot, tgt.short_name, tgt.start_param)
            return web, tgt.gid
        if post is None:
            post = await self._ensure_bot_post(client, tgt)
        btn_url = _tuberg_webapp_url(post)
        if not btn_url:
            raise TubergError("в посте бота нет web_app-кнопки миниаппа")
        gid = tgt.gid
        try:
            gid = extract_gid(btn_url)
        except TubergError:
            pass
        web = await client.request_webview_button(
            tgt.bot, btn_url, start_param=tgt.start_param
        )
        return web, gid or tgt.gid

    async def _participate_one(self, account: AccountRecord, tgt: TubergTarget) -> tuple[str, str]:
        async with create_client(self.config, account) as client:
            post = None
            if tgt.mode == "deep":
                post = await self._ensure_bot_post(client, tgt)
                await self._join_condition_channels(client, post, tgt.bot)
            web, gid = await self._open_webview(client, tgt, post)
        init_data = str(web.get("init_data") or "")
        if not init_data:
            return "error", "webview: нет tgWebAppData"
        tc = TubergClient(origin_of(web["url"]), init_data, gid=gid, fp=build_fingerprint(account.id))
        try:
            data = await tc.participate()
        except TubergLocked as exc:
            when = ""
            if exc.locked_until:
                when = " до " + time.strftime("%H:%M:%S", time.localtime(exc.locked_until))
            return "locked", f"аккаунт заблокирован розыгрышем{when}"
        except TubergError as exc:
            return "error", str(exc)
        finally:
            await tc.aclose()
        status = str(data.get("status") or "")
        daily_note = ""
        if status in ("joined", "already"):
            daily_note = await self._claim_daily(tc, data)
        if status == "joined":
            return "ok", "ok" + daily_note
        if status == "already":
            return "already", "уже участвует" + daily_note
        if status == "conditions_failed":
            missing = []
            for cond in data.get("conditions") or []:
                if str(cond.get("status")) in ("fail", "unknown"):
                    missing.append(str(cond.get("key") or cond.get("title") or "?"))
            return "conditions", "условия не выполнены: " + (", ".join(missing) or "неизвестно")
        return status or "unknown", str(data.get("error") or status or "неизвестный ответ")

    async def _claim_daily(self, tc: TubergClient, data: dict) -> str:
        """Забрать жетон дня после входа в миниапп (в т.ч. при повторном реф-входе)."""
        daily_fn = getattr(tc, "daily", None)
        if daily_fn is None:
            return ""
        state = data.get("state") if isinstance(data.get("state"), dict) else {}
        me = state.get("me") if isinstance(state.get("me"), dict) else data.get("me")
        daily = me.get("daily") if isinstance(me, dict) else None
        if isinstance(daily, dict) and daily.get("done"):
            return "; жетон дня: уже забран сегодня"
        try:
            res = await daily_fn()
        except TubergLocked as exc:
            return f"; жетон дня: заблокировано ({exc.code})"
        except TubergError as exc:
            return f"; жетон дня: не удалось ({exc})"
        if res.get("ok") is False:
            code = str(res.get("status") or "?")
            if code in {"already", "done", "claimed", "taken"}:
                return "; жетон дня: уже забран сегодня"
            if code == "not_participant":
                return "; жетон дня: недоступно (не участник розыгрыша)"
            return f"; жетон дня: не удалось ({code})"
        note = "; жетон дня: забран"
        tickets = res.get("tickets")
        if tickets is not None:
            note += f" (жетонов: {tickets})"
        return note

    async def _polite_delay(self, stop_event: asyncio.Event | None) -> bool:
        """Пауза между аккаунтами. Возвращает True, если остановлены."""
        lo = float(getattr(self.config, "min_action_delay", 0) or 0)
        hi = float(getattr(self.config, "max_action_delay", 0) or 0)
        if hi < lo:
            hi = lo
        delay = random.uniform(lo, hi) if hi > 0 else 0.0
        if delay > 0:
            await asyncio.sleep(delay)
        return bool(stop_event is not None and stop_event.is_set())