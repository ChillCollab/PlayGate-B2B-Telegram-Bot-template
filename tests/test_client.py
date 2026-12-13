import json
from decimal import Decimal

import httpx
import pytest
import respx

from bot.client import ApiError, InsufficientFunds, PriceChanged, RateLimited
from tests.conftest import BASE


def err(code, message="", status=400, **extra):
    return httpx.Response(status, json={"error": {"code": code, "message": message, **extra}})


@respx.mock
async def test_auth_header_and_decimal_balance(client):
    route = respx.get(f"{BASE}/balance").respond(json={"balance": "497.97"})
    assert await client.balance() == Decimal("497.97")
    assert route.calls[0].request.headers["Authorization"] == "Bearer pgb2b_test_abc"


@respx.mock
async def test_post_body_and_expected_price_as_string(client):
    route = respx.post(f"{BASE}/steam-topups").respond(201, json={"id": 1, "status": "processing"})
    await client.steam_topup(external_id="x1", steam_login="gamer", amount="1000", currency="RUB",
                             expected_price=Decimal("11.11"))
    body = json.loads(route.calls[0].request.content)
    assert body == {"external_id": "x1", "steam_login": "gamer", "amount": "1000", "currency": "RUB",
                    "expected_price": "11.11"}


@respx.mock
async def test_5xx_retried_with_same_external_id(client, sleeps):
    route = respx.post(f"{BASE}/goods/orders").mock(side_effect=[
        err("internal", status=500), httpx.Response(200, json={"id": 5, "status": "processing"})])
    res = await client.goods_order(item_id=1, quantity=1, external_id="same", expected_price="1.07")
    assert res["id"] == 5 and route.call_count == 2
    bodies = [json.loads(c.request.content) for c in route.calls]
    assert bodies[0] == bodies[1] and bodies[0]["external_id"] == "same"
    assert len(sleeps) == 1


@respx.mock
async def test_network_error_retried(client):
    route = respx.get(f"{BASE}/balance").mock(side_effect=[httpx.ConnectError("boom"), httpx.Response(200, json={"balance": "1"})])
    assert await client.balance() == 1
    assert route.call_count == 2


@respx.mock
async def test_429_waits_retry_after(client, sleeps):
    respx.get(f"{BASE}/balance").mock(side_effect=[
        httpx.Response(429, headers={"Retry-After": "7"}, json={"error": {"code": "rate_limited", "message": ""}}),
        httpx.Response(200, json={"balance": "2"})])
    await client.balance()
    assert sleeps == [7.0]


@respx.mock
async def test_429_gives_up_as_rate_limited(client):
    respx.get(f"{BASE}/balance").respond(429, headers={"Retry-After": "1"}, json={"error": {"code": "rate_limited"}})
    with pytest.raises(RateLimited):
        await client.balance()


@respx.mock
async def test_daily_limit_not_retried(client):
    route = respx.post(f"{BASE}/orders").respond(429, json={"error": {"code": "daily_limit", "message": "лимит"}})
    with pytest.raises(ApiError) as e:
        await client.order(product_id=1, external_id="a", expected_price="1")
    assert e.value.code == "daily_limit" and route.call_count == 1


@respx.mock
async def test_price_changed_has_current_price_and_is_not_retried(client):
    route = respx.post(f"{BASE}/steam-topups").mock(return_value=err("price_changed", status=409, current_price="11.50"))
    with pytest.raises(PriceChanged) as e:
        await client.steam_topup(external_id="a", steam_login="l", amount="1", currency="USD", expected_price="11.11")
    assert e.value.current_price == Decimal("11.50") and route.call_count == 1


@respx.mock
async def test_insufficient_funds(client):
    respx.post(f"{BASE}/orders").mock(return_value=err("insufficient_funds", status=402))
    with pytest.raises(InsufficientFunds):
        await client.order(product_id=1, external_id="a", expected_price="1")


@respx.mock
async def test_gives_up_after_attempts_on_500(client):
    route = respx.get(f"{BASE}/balance").mock(return_value=err("internal", status=500))
    with pytest.raises(ApiError) as e:
        await client.balance()
    assert e.value.status == 500 and route.call_count == client.max_attempts
