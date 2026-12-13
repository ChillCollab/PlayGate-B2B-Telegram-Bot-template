"""Проверка без Telegram: покупка аккаунта Steam тестовым ключом через тот же сервис, что и в боте.

    PLAYGATE_API_KEY=pgb2b_test_... python -m scripts.smoke_sandbox

Тестовый ключ поддерживает каталог и аккаунты Steam (/catalog, /orders); пополнения Steam и /goods — только с боевым.
Test keys support /catalog and /orders only; Steam top-ups and /goods need a live key. Docs: https://b2b.playgate.store/docs
"""
import asyncio
import os

from bot.client import PlayGateClient
from bot.payments import DemoPayments
from bot.service import OrderService
from bot.storage import Storage


async def main() -> None:
    key = os.environ["PLAYGATE_API_KEY"]
    if not key.startswith("pgb2b_test_"):
        raise SystemExit("Нужен ТЕСТОВЫЙ ключ pgb2b_test_… / a TEST key is required")
    client = PlayGateClient(key, os.environ.get("PLAYGATE_BASE_URL", "https://b2b.playgate.store/api/v1"))
    db = Storage(":memory:")
    out: list[str] = []

    async def notify(chat_id, text, buttons=None):
        out.append(text)

    svc = OrderService(client, db, DemoPayments(), notify)
    print("balance:", await client.balance())
    items = [i for i in (await client.catalog()).get("items", []) if i.get("in_stock")]
    if not items:
        raise SystemExit("в каталоге нет товаров в наличии / nothing in stock")
    item = items[0]
    order = await db.create(chat_id=1, kind="account", title=item["game"], cost=item["price"], price=item["price"],
                            params={"product_id": item["product_id"]})
    await svc.on_payment_confirmed(order.id)           # «покупатель оплатил»
    await svc.on_payment_confirmed(order.id)           # повтор подтверждения оплаты ничего не ломает
    await svc.refresh(await db.get(order.id))          # повторный опрос не выдаёт второй раз
    again = await client.order(product_id=item["product_id"], external_id=order.external_id, expected_price=item["price"])
    print("retry with same external_id returns the same order:", again["id"] == (await db.get(order.id)).api_id)
    print("messages to buyer:", len(out))
    print(out[0] if out else "—")
    await client.aclose()


asyncio.run(main())
