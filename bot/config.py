"""Настройки из переменных окружения / .env. Settings from environment variables / .env."""
from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal


def _bool(v: str | None) -> bool:
    return (v or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    bot_token: str
    api_key: str
    base_url: str = "https://b2b.playgate.store/api/v1"
    webhook_secret: str = ""
    webhook_host: str = "0.0.0.0"
    webhook_port: int = 8080
    webhook_path: str = "/hooks/pgb2b"
    poll_interval: int = 10
    markup_percent: Decimal = Decimal(0)
    payment_provider: str = "demo"
    allow_demo_with_live_key: bool = False
    allowed_user_ids: frozenset[int] = frozenset()
    db_path: str = "data/bot.sqlite3"
    log_level: str = "INFO"

    @property
    def sandbox(self) -> bool:
        return self.api_key.startswith("pgb2b_test_")

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Settings":
        e = os.environ if env is None else env
        for name in ("BOT_TOKEN", "PLAYGATE_API_KEY"):
            if not e.get(name):
                raise SystemExit(f"{name} не задан. Скопируйте .env.example в .env / {name} is not set, see .env.example")
        ids = frozenset(int(x) for x in (e.get("ALLOWED_USER_IDS") or "").replace(" ", "").split(",") if x)
        return cls(
            bot_token=e["BOT_TOKEN"],
            api_key=e["PLAYGATE_API_KEY"],
            base_url=(e.get("PLAYGATE_BASE_URL") or cls.base_url).rstrip("/"),
            webhook_secret=e.get("PLAYGATE_WEBHOOK_SECRET", ""),
            webhook_host=e.get("WEBHOOK_HOST", "0.0.0.0"),
            webhook_port=int(e.get("WEBHOOK_PORT") or 8080),
            webhook_path=e.get("WEBHOOK_PATH", "/hooks/pgb2b"),
            poll_interval=int(e.get("POLL_INTERVAL_SECONDS") or 10),
            markup_percent=Decimal(e.get("MARKUP_PERCENT") or "0"),
            payment_provider=e.get("PAYMENT_PROVIDER", "demo"),
            allow_demo_with_live_key=_bool(e.get("ALLOW_DEMO_WITH_LIVE_KEY")),
            allowed_user_ids=ids,
            db_path=e.get("DB_PATH", "data/bot.sqlite3"),
            log_level=e.get("LOG_LEVEL", "INFO"),
        )
