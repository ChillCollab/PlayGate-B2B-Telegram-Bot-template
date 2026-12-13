# Example Telegram bot for the PlayGate B2B API

[Русский](README.md) · MIT license

A working example bot in **Python 3.11+ / aiogram 3** that sells digital goods through the REST API of
[PlayGate B2B](https://b2b.playgate.store), a wholesale platform for resellers. Use it as a starting point for your shop.
Full API docs: **https://b2b.playgate.store/docs** (machine-readable: `/api/openapi.json`).

## What it does

| Flow | What happens |
|---|---|
| 💳 **Steam wallet top-up** | login → currency → amount → price quote (`/steam-topups/quote`) → payment → `POST /steam-topups` → status via webhook or polling |
| 🎮 **Top-ups & keys** | search `/goods` → buyer fields (player ID, server, @username) → ID check (`/goods/validate`) → payment → `POST /goods/orders` → codes or "credited" |
| 🧾 **Steam accounts** | search `/catalog` → payment → `POST /orders` → login/password and a "Steam Guard code" button |

Reliability (all covered by tests):

- **Safe retries.** `external_id` is generated once with the order and persisted. Every retry (network drop, `5xx`,
  bot restart) reuses it, so you are never charged twice.
- **`expected_price`** is always your API price, not the buyer's price. Price moved → `409 price_changed`, nothing
  charged, the buyer is refunded.
- **`402 insufficient_funds`** is *your* B2B balance: the buyer is refunded, you get an alert (set `ALLOWED_USER_IDS`).
- **`429`**: the client waits `Retry-After` and retries.
- **Webhooks** are verified with HMAC-SHA256 (`X-PGB2B-Signature`), rejected when older than 5 minutes, deduplicated by
  `event_id`; `sandbox`/`ping` events never deliver anything. A webhook is only a hint: the bot re-reads the order.
  Polling of unfinished orders covers lost webhooks.
- Delivery and refund happen **exactly once** even if a webhook and a poll race.
- Passwords and codes are **not stored** by the bot; they are fetched from the API at delivery time.

## Quick start

1. **Test key.** Sign in to [b2b.playgate.store](https://b2b.playgate.store) → "API and webhooks" → "New key" →
   "Test". The `pgb2b_test_…` key is shown once. It spends no money (test balance: 1000 USDT).
2. **Bot token** from [@BotFather](https://t.me/BotFather).
3. **Config:** `cp .env.example .env`, then set `BOT_TOKEN` and `PLAYGATE_API_KEY`.
4. **Run:**
   ```bash
   python -m venv .venv && . .venv/bin/activate
   pip install -r requirements.txt
   python -m bot
   ```
   or `docker compose up --build`.

> **What works with a test key.** Per the docs, test keys support the catalog and Steam accounts (`/catalog`,
> `/orders`); other methods return `501 sandbox_unsupported`. So "Steam accounts" runs end to end on a test key;
> Steam top-ups and "Top-ups & keys" need a live key (`pgb2b_live_…`, which spends your real balance).
> Check a key without Telegram: `PLAYGATE_API_KEY=pgb2b_test_… python -m scripts.smoke_sandbox`.

## Webhooks (optional)

Without webhooks the bot polls (`POLL_INTERVAL_SECONDS`). To enable them: set the URL
`https://your-domain/hooks/pgb2b` in the cabinet (**https on port 443 only**, so put a TLS proxy such as nginx or
Caddy in front of `WEBHOOK_PORT`), copy the one-time `whsec_…` secret into `PLAYGATE_WEBHOOK_SECRET`, and use
`POST /webhooks/test` to send a `ping`.

## Buyer payment is a placeholder

There are **no real payment providers** in this repo. [`bot/payments.py`](bot/payments.py) defines a
`PaymentProvider` interface and a demo implementation that takes no money. To plug in your own cash desk:

1. Implement `create_invoice(order)` and `refund(order)`.
2. When your provider confirms payment, call `service.on_payment_confirmed(order.id)`.
3. Register the class in `get_provider` and set `PAYMENT_PROVIDER`.

Payment comes *before* the API call because the API charges your prepaid balance immediately; `refund` runs if the
order fails. With a live key the demo provider is refused unless `ALLOW_DEMO_WITH_LIVE_KEY=1`.

Steam login check: the public API has no separate "check login" call; a bad login returns `422 login_not_refillable`
on creation (nothing is charged on the B2B side) and the bot refunds the buyer.

## Where to change things

`bot/texts.py` and `bot/handlers.py` (Telegram UI) · `bot/payments.py` (your cash desk) · `bot/pricing.py` and
`MARKUP_PERCENT` (buyer price) · `bot/service.py` (order lifecycle) · `bot/client.py` (API client) ·
`bot/webhook.py` (webhooks and signatures).

Not included (see the [API docs](https://b2b.playgate.store/docs)): buyer password fields (`type: "secret"`), Steam
gifts, eSIM QR codes, code claims, support tickets.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

## License

[MIT](LICENSE). This is an example: review payment, refund and access logic before going live.
