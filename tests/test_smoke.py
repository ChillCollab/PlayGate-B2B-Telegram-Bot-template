import pytest

from bot.client import PlayGateClient
from bot.config import Settings
from bot.handlers import build_router
from bot.payments import DemoPayments, get_provider
from bot.service import OrderService
from bot.storage import Storage


def settings(key="pgb2b_test_x", **kw):
    return Settings.from_env({"BOT_TOKEN": "1:x", "PLAYGATE_API_KEY": key, **kw})


def test_router_builds():
    s, db = settings(), Storage(":memory:")
    c = PlayGateClient(s.api_key, s.base_url)
    build_router(s, c, db, DemoPayments(), OrderService(c, db, DemoPayments(), None))  # type: ignore[arg-type]


def test_demo_payments_refused_with_live_key():
    with pytest.raises(SystemExit):
        get_provider(settings("pgb2b_live_x"))
    get_provider(settings("pgb2b_live_x", ALLOW_DEMO_WITH_LIVE_KEY="1"))
    get_provider(settings())


def test_missing_env_exits():
    with pytest.raises(SystemExit):
        Settings.from_env({})
