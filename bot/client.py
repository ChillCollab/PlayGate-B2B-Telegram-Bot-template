"""Клиент REST API PlayGate B2B. Docs: https://b2b.playgate.store/docs

Что здесь важно / what matters here:
* суммы — Decimal из строк, не float;
* покупки безопасно повторяются: тот же ``external_id`` вернёт ту же операцию (200) и не спишет деньги второй раз,
  поэтому на сетевых ошибках и 5xx POST повторяется без опаски;
* ``429`` — ждём ``Retry-After`` и повторяем;
* остальные ошибки превращаются в ApiError с кодом (``error.code``), а не текстом.
"""
from __future__ import annotations

import asyncio
import logging
from decimal import Decimal
from typing import Any

import httpx

log = logging.getLogger(__name__)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = "", current_price: str | None = None,
                 retry_after: float | None = None):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message = status, code, message
        self.current_price = Decimal(current_price) if current_price else None
        self.retry_after = retry_after


class PriceChanged(ApiError):
    """409 price_changed — ничего не списано; ``current_price`` — цена сейчас."""


class InsufficientFunds(ApiError):
    """402 insufficient_funds — на вашем балансе в PlayGate B2B не хватает денег."""


class RateLimited(ApiError):
    """429 rate_limited, повторы исчерпаны."""


_SPECIAL = {"price_changed": PriceChanged, "insufficient_funds": InsufficientFunds, "rate_limited": RateLimited}


def _error_from(resp: httpx.Response) -> ApiError:
    try:
        err = resp.json().get("error") or {}
    except ValueError:
        err = {}
    code = err.get("code") or f"http_{resp.status_code}"
    ra = resp.headers.get("Retry-After")
    cls = _SPECIAL.get(code, ApiError)
    return cls(resp.status_code, code, err.get("message", ""), err.get("current_price"),
               float(ra) if ra and ra.replace(".", "", 1).isdigit() else None)


class PlayGateClient:
    def __init__(self, api_key: str, base_url: str = "https://b2b.playgate.store/api/v1", *,
                 http: httpx.AsyncClient | None = None, max_attempts: int = 4, max_wait: float = 30.0,
                 sleep=asyncio.sleep):
        self._http = http or httpx.AsyncClient(timeout=20.0)
        self._own_http = http is None
        self.base_url = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
        self.max_attempts, self.max_wait, self._sleep = max_attempts, max_wait, sleep

    async def aclose(self) -> None:
        if self._own_http:
            await self._http.aclose()

    async def _request(self, method: str, path: str, *, params: dict | None = None,
                       json: dict | None = None) -> dict[str, Any]:
        last: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                resp = await self._http.request(method, self.base_url + path, params=params, json=json,
                                                headers=self._headers)
            except httpx.TransportError as e:  # обрыв сети, таймаут: повтор безопасен благодаря external_id
                last = e
                log.warning("network error on %s %s (attempt %d): %s", method, path, attempt, e)
                await self._sleep(min(2 ** attempt, self.max_wait))
                continue
            if resp.status_code < 300:
                return resp.json() if resp.content else {}
            err = _error_from(resp)
            if resp.status_code == 429 and err.code in {"rate_limited"} and attempt < self.max_attempts:
                await self._sleep(min(err.retry_after or 2 ** attempt, self.max_wait))
                last = err
                continue
            if resp.status_code >= 500 and attempt < self.max_attempts:
                last = err
                await self._sleep(min(2 ** attempt, self.max_wait))
                continue
            raise err
        if isinstance(last, ApiError):
            raise last
        raise ApiError(0, "network_error", str(last))

    # --- общее ---
    async def ping(self) -> dict:
        return await self._request("GET", "/ping")

    async def balance(self) -> Decimal:
        return Decimal((await self._request("GET", "/balance"))["balance"])

    # --- пополнение Steam ---
    async def steam_info(self) -> dict:
        return await self._request("GET", "/steam-topups/info")

    async def steam_quote(self, amount: str, currency: str) -> dict:
        return await self._request("GET", "/steam-topups/quote", params={"amount": amount, "currency": currency})

    async def steam_topup(self, *, external_id: str, steam_login: str, amount: str, currency: str,
                          expected_price: Decimal | str) -> dict:
        return await self._request("POST", "/steam-topups", json={
            "external_id": external_id, "steam_login": steam_login, "amount": amount,
            "currency": currency, "expected_price": str(expected_price)})

    async def steam_topup_status(self, topup_id: int) -> dict:
        return await self._request("GET", f"/steam-topups/{topup_id}")

    # --- каталог ключей, карт и пополнений ---
    async def goods(self, **params: Any) -> dict:
        return await self._request("GET", "/goods", params={k: v for k, v in params.items() if v is not None})

    async def goods_validate(self, item_id: int, fields: dict[str, str]) -> dict:
        return await self._request("POST", "/goods/validate", json={"item_id": item_id, "fields": fields})

    async def goods_order(self, *, item_id: int, quantity: int, external_id: str, expected_price: Decimal | str,
                          fields: dict[str, str] | None = None) -> dict:
        body: dict[str, Any] = {"item_id": item_id, "quantity": quantity, "external_id": external_id,
                                "expected_price": str(expected_price)}
        if fields:
            body["fields"] = fields
        return await self._request("POST", "/goods/orders", json=body)

    async def goods_order_status(self, order_id: int) -> dict:
        return await self._request("GET", f"/goods/orders/{order_id}")

    async def goods_confirmation_code(self, order_id: int, code: str) -> dict:
        return await self._request("POST", f"/goods/orders/{order_id}/confirmation-code", json={"code": code})

    # --- аккаунты Steam (работает и с тестовым ключом) ---
    async def catalog(self, q: str | None = None) -> dict:
        return await self._request("GET", "/catalog", params={"q": q} if q else None)

    async def order(self, *, product_id: int, external_id: str, expected_price: Decimal | str) -> dict:
        return await self._request("POST", "/orders", json={
            "product_id": product_id, "external_id": external_id, "expected_price": str(expected_price)})

    async def order_status(self, order_id: int) -> dict:
        return await self._request("GET", f"/orders/{order_id}")

    async def guard_code(self, order_id: int) -> dict:
        return await self._request("POST", f"/orders/{order_id}/guard-code", json={})
