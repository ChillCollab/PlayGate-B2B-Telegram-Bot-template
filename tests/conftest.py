import pytest

from bot.client import PlayGateClient

BASE = "https://api.test/api/v1"


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def client(sleeps):
    async def fake_sleep(s):
        sleeps.append(s)

    return PlayGateClient("pgb2b_test_abc", BASE, sleep=fake_sleep)
