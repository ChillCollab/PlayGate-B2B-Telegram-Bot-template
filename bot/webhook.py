"""Приём вебхуков PlayGate B2B и проверка подписи. Docs: https://b2b.playgate.store/docs

Подпись: заголовок ``X-PGB2B-Signature: t=<unix>,v1=<hex>``, v1 = HMAC-SHA256(секрет, "<t>.<сырое тело>").
Считаем от тела как пришло, до разбора JSON; отклоняем, если t старше 5 минут.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from typing import Awaitable, Callable

from aiohttp import web

log = logging.getLogger(__name__)
TOLERANCE_SECONDS = 300


def verify_signature(secret: str, header: str, body: bytes, *, now: float | None = None) -> bool:
    if not secret or not header:
        return False
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
    except ValueError:
        return False
    t, sig = parts.get("t", ""), parts.get("v1", "")
    if not t.isdigit() or abs((now if now is not None else time.time()) - int(t)) > TOLERANCE_SECONDS:
        return False
    mac = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(mac, sig)


def sign(secret: str, body: bytes, *, t: int | None = None) -> str:
    """Для тестов и локальной отладки / for tests and local debugging."""
    t = int(time.time()) if t is None else t
    mac = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


EventHandler = Callable[[dict], Awaitable[None]]


def make_app(secret: str, path: str, on_event: EventHandler, is_seen: Callable[[str], Awaitable[bool]],
             mark_seen: Callable[[str], Awaitable[None]]) -> web.Application:
    """``is_seen(event_id)`` → True, если событие уже обработано (вебхук может прийти дважды).
    Помечаем только после успеха: при ошибке вернём 500 и платформа повторит."""

    async def handle(request: web.Request) -> web.Response:
        body = await request.read()
        if not verify_signature(secret, request.headers.get("X-PGB2B-Signature", ""), body):
            return web.json_response({"error": "bad signature"}, status=401)
        try:
            event = json.loads(body)
        except ValueError:
            return web.json_response({"error": "bad json"}, status=400)
        event_id = event.get("event_id", "")
        if event.get("type") == "ping" or event.get("sandbox") or str(event_id).startswith(("sandbox:", "ping:")):
            return web.json_response({"ok": True, "ignored": True})  # тестовые события товар не выдают
        if event_id and await is_seen(event_id):
            return web.json_response({"ok": True, "duplicate": True})
        try:
            await on_event(event)
            if event_id:
                await mark_seen(event_id)
        except Exception:
            log.exception("webhook handler failed for %s", event_id)
            return web.json_response({"error": "internal"}, status=500)  # платформа повторит позже
        return web.json_response({"ok": True})

    app = web.Application()
    app.router.add_post(path, handle)
    return app
