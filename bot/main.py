from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiohttp import web
from dotenv import load_dotenv

from .client import PlayGateClient
from .config import Settings
from .handlers import build_router
from .payments import get_provider
from .service import OrderService
from .storage import Storage
from .webhook import make_app

log = logging.getLogger("bot")


async def poll_loop(service: OrderService, db: Storage, interval: int) -> None:
    """Страховка к вебхукам: вебхук может потеряться, а состояние всегда можно спросить."""
    while True:
        try:
            for order in await db.open_orders():
                await service.refresh(order)
                await asyncio.sleep(0.2)  # не упираемся в лимит 120 запросов в минуту
        except Exception:
            log.exception("poll loop error")
        await asyncio.sleep(interval)


async def run() -> None:
    load_dotenv()
    s = Settings.from_env()
    logging.basicConfig(level=s.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    payments = get_provider(s)
    bot = Bot(s.bot_token)
    client = PlayGateClient(s.api_key, s.base_url)
    db = Storage(s.db_path)

    async def notify(chat_id: int, text: str, buttons=None) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d)] for t, d in buttons]) if buttons else None
        await bot.send_message(chat_id, text, reply_markup=markup)

    service = OrderService(client, db, payments, notify, admin_chat_id=next(iter(s.allowed_user_ids), None))
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(build_router(s, client, db, payments, service))

    runner = None
    if s.webhook_secret:
        app = make_app(s.webhook_secret, s.webhook_path, service.on_webhook_event, db.event_seen, db.mark_event)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, s.webhook_host, s.webhook_port).start()
        log.info("webhooks on %s:%s%s", s.webhook_host, s.webhook_port, s.webhook_path)
    else:
        log.info("PLAYGATE_WEBHOOK_SECRET is empty: webhooks off, polling only")
    log.info("mode: %s key", "TEST (sandbox)" if s.sandbox else "LIVE")

    poller = asyncio.create_task(poll_loop(service, db, s.poll_interval))
    try:
        await dp.start_polling(bot)
    finally:
        poller.cancel()
        if runner:
            await runner.cleanup()
        await client.aclose()
        await bot.session.close()
