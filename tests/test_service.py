from decimal import Decimal

import pytest

from bot.client import ApiError, InsufficientFunds, PriceChanged
from bot.payments import DemoPayments
from bot.pricing import buyer_price
from bot.service import OrderService
from bot.storage import Storage


class FakeClient:
    def __init__(self):
        self.calls, self.create_result, self.status_result = [], {"id": 77, "status": "processing"}, {}

    async def steam_topup(self, **kw):
        self.calls.append(("steam_topup", kw))
        if isinstance(self.create_result, Exception):
            raise self.create_result
        return self.create_result

    async def steam_topup_status(self, i):
        return self.status_result

    async def goods_order(self, **kw):
        self.calls.append(("goods_order", kw))
        if isinstance(self.create_result, Exception):
            raise self.create_result
        return self.create_result

    async def goods_order_status(self, i):
        return self.status_result


class Spy(DemoPayments):
    def __init__(self):
        self.refunds = []

    async def refund(self, order):
        self.refunds.append(order.id)


@pytest.fixture
async def env():
    db, client, pay, sent = Storage(":memory:"), FakeClient(), Spy(), []

    async def notify(chat, text, buttons=None):
        sent.append((chat, text, buttons))

    svc = OrderService(client, db, pay, notify, admin_chat_id=999)
    return db, client, pay, sent, svc


async def topup_order(db):
    return await db.create(chat_id=1, kind="steam_topup", title="Steam", cost="11.11", price="11.50",
                           params={"login": "gamer", "amount": "1000", "currency": "RUB"})


async def test_happy_path_delivers_once_even_if_webhook_and_poll_race(env):
    db, client, pay, sent, svc = env
    o = await topup_order(db)
    await svc.on_payment_confirmed(o.id)
    assert client.calls[0][1]["expected_price"] == "11.11"  # в API уходит ваша цена, не цена покупателя
    client.status_result = {"id": 77, "status": "completed"}
    o = await db.get(o.id)
    await svc.refresh(o)
    await svc.on_webhook_event({"data": {"external_id": o.external_id}})
    await svc.refresh(o)
    assert [s for s in sent if "пополнен" in s[1]].__len__() == 1
    assert pay.refunds == []


async def test_payment_confirmation_is_idempotent(env):
    db, client, pay, sent, svc = env
    o = await topup_order(db)
    await svc.on_payment_confirmed(o.id)
    await svc.on_payment_confirmed(o.id)
    assert len(client.calls) == 1


async def test_price_changed_refunds_buyer_once(env):
    db, client, pay, sent, svc = env
    client.create_result = PriceChanged(409, "price_changed", "", "12.00")
    o = await topup_order(db)
    await svc.on_payment_confirmed(o.id)
    assert pay.refunds == [o.id] and "12.00" in sent[-1][1]
    assert (await db.get(o.id)).outcome == "refunded"


async def test_insufficient_funds_refunds_buyer_and_alerts_owner(env):
    db, client, pay, sent, svc = env
    client.create_result = InsufficientFunds(402, "insufficient_funds")
    o = await topup_order(db)
    await svc.on_payment_confirmed(o.id)
    assert pay.refunds == [o.id]
    assert any(chat == 999 for chat, *_ in sent)


async def test_login_not_refillable_refunds(env):
    db, client, pay, sent, svc = env
    client.create_result = ApiError(422, "login_not_refillable", "x")
    o = await topup_order(db)
    await svc.on_payment_confirmed(o.id)
    assert pay.refunds == [o.id] and "логин" in sent[-1][1].lower()


async def test_server_error_keeps_paid_and_retries_with_same_external_id(env):
    db, client, pay, sent, svc = env
    client.create_result = ApiError(500, "internal")
    o = await topup_order(db)
    await svc.on_payment_confirmed(o.id)
    assert pay.refunds == [] and (await db.get(o.id)).state == "paid"
    client.create_result = {"id": 5, "status": "processing"}
    await svc.refresh(await db.get(o.id))
    ids = {c[1]["external_id"] for c in client.calls}
    assert ids == {o.external_id} and (await db.get(o.id)).state == "submitted"


async def test_failed_order_refunds(env):
    db, client, pay, sent, svc = env
    o = await topup_order(db)
    await svc.on_payment_confirmed(o.id)
    client.status_result = {"id": 77, "status": "failed"}
    await svc.refresh(await db.get(o.id))
    await svc.refresh(await db.get(o.id))
    assert pay.refunds == [o.id]


async def test_goods_codes_delivered_from_get_not_from_create(env):
    db, client, pay, sent, svc = env
    o = await db.create(chat_id=1, kind="goods", title="Card", cost="95.96", price="96", params={"item_id": 812, "quantity": 1, "fields": {}})
    await svc.on_payment_confirmed(o.id)
    client.status_result = {"id": 77, "status": "completed", "codes": [{"code": "AAAA-BBBB", "pin": "1234"}]}
    await svc.refresh(await db.get(o.id))
    assert "AAAA-BBBB" in sent[-1][1] and "1234" in sent[-1][1]


async def test_confirmation_code_flow(env):
    db, client, pay, sent, svc = env
    o = await db.create(chat_id=1, kind="goods", title="Gems", cost="2.39", price="2.5", params={"item_id": 1, "quantity": 1, "fields": {"login": "a@b.c"}})
    await svc.on_payment_confirmed(o.id)
    client.status_result = {"id": 77, "status": "processing", "action_required": {"type": "confirmation_code"}}
    await svc.refresh(await db.get(o.id))
    await svc.refresh(await db.get(o.id))
    assert len([s for s in sent if "код" in s[1].lower()]) == 1  # попросили один раз
    assert (await db.awaiting_code(1)).id == o.id


def test_buyer_price_rounds_up():
    assert buyer_price(Decimal("1.07"), Decimal(0)) == Decimal("1.07")
    assert buyer_price(Decimal("1.07"), Decimal(10)) == Decimal("1.18")
