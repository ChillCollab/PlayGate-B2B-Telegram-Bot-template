import json
import time

from aiohttp.test_utils import TestClient, TestServer

from bot.webhook import make_app, sign, verify_signature

SECRET = "whsec_test"
BODY = json.dumps({"event_id": "goods_order.completed:5", "type": "goods_order.completed",
                   "data": {"goods_order_id": 5, "external_id": "tg-1"}}).encode()


def test_valid_signature():
    assert verify_signature(SECRET, sign(SECRET, BODY), BODY)


def test_tampered_body_rejected():
    assert not verify_signature(SECRET, sign(SECRET, BODY), BODY + b" ")


def test_wrong_secret_rejected():
    assert not verify_signature("other", sign(SECRET, BODY), BODY)


def test_old_timestamp_rejected():
    old = int(time.time()) - 301
    assert not verify_signature(SECRET, sign(SECRET, BODY, t=old), BODY)


def test_garbage_headers_rejected():
    for h in ("", "garbage", "t=abc,v1=00", "t=,v1=", "v1=00"):
        assert not verify_signature(SECRET, h, BODY)
    assert not verify_signature("", sign("", BODY), BODY)


async def _client(events, seen):
    async def on_event(e):
        events.append(e)

    async def is_seen(i):
        return i in seen

    async def mark(i):
        seen.add(i)

    return TestClient(TestServer(make_app(SECRET, "/hooks", on_event, is_seen, mark)))


async def test_endpoint_accepts_signed_and_dedupes():
    events, seen = [], set()
    async with await _client(events, seen) as c:
        h = {"X-PGB2B-Signature": sign(SECRET, BODY)}
        assert (await c.post("/hooks", data=BODY, headers=h)).status == 200
        r = await c.post("/hooks", data=BODY, headers=h)
        assert (await r.json())["duplicate"] is True
    assert len(events) == 1


async def test_endpoint_rejects_bad_signature():
    events, seen = [], set()
    async with await _client(events, seen) as c:
        assert (await c.post("/hooks", data=BODY, headers={"X-PGB2B-Signature": "t=1,v1=00"})).status == 401
    assert events == []


async def test_sandbox_and_ping_events_are_ignored():
    events, seen = [], set()
    body = json.dumps({"event_id": "sandbox:order.completed:1", "type": "order.completed", "sandbox": True, "data": {}}).encode()
    async with await _client(events, seen) as c:
        r = await c.post("/hooks", data=body, headers={"X-PGB2B-Signature": sign(SECRET, body)})
        assert r.status == 200
    assert events == []


async def test_handler_error_returns_500_and_is_not_marked_seen():
    seen = set()

    async def boom(e):
        raise RuntimeError("x")

    async def is_seen(i):
        return i in seen

    async def mark(i):
        seen.add(i)

    async with TestClient(TestServer(make_app(SECRET, "/hooks", boom, is_seen, mark))) as c:
        r = await c.post("/hooks", data=BODY, headers={"X-PGB2B-Signature": sign(SECRET, BODY)})
        assert r.status == 500
    assert not seen
