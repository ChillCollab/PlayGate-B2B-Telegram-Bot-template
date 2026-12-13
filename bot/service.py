"""Жизненный цикл заказа: оплата → заказ в API → ожидание → выдача или возврат.

Ничего здесь не знает про Telegram: сообщения уходят через ``notify``, а оплата — через PaymentProvider.
Точки входа: ``on_payment_confirmed`` (касса подтвердила оплату), ``refresh`` (вебхук или опрос).
"""
from __future__ import annotations

import logging
from decimal import Decimal
from typing import Awaitable, Callable

from . import texts
from .client import ApiError, InsufficientFunds, PlayGateClient, PriceChanged
from .payments import PaymentProvider
from .storage import Order, Storage

log = logging.getLogger(__name__)

# notify(chat_id, text, buttons) — buttons: [(подпись, callback_data)]
Notify = Callable[[int, str, "list[tuple[str, str]] | None"], Awaitable[None]]


class OrderService:
    def __init__(self, client: PlayGateClient, storage: Storage, payments: PaymentProvider, notify: Notify,
                 admin_chat_id: int | None = None):
        self.client, self.db, self.payments, self.notify = client, storage, payments, notify
        self.admin_chat_id = admin_chat_id

    # ---------- оплата ----------
    async def on_payment_confirmed(self, order_id: int) -> None:
        """Вызывайте, когда ваша касса подтвердила оплату покупателя."""
        if not await self.db.set_state(order_id, "paid", only_from=("new",)):
            return  # повторное подтверждение оплаты — ничего не делаем
        order = await self.db.get(order_id)
        await self.submit(order)  # type: ignore[arg-type]

    # ---------- создание заказа в API ----------
    async def submit(self, order: Order) -> None:
        """Отправляет заказ в API. Безопасно вызывать повторно: тот же external_id вернёт ту же операцию."""
        p = order.params
        try:
            if order.kind == "steam_topup":
                res = await self.client.steam_topup(external_id=order.external_id, steam_login=p["login"],
                                                    amount=p["amount"], currency=p["currency"],
                                                    expected_price=order.cost)
            elif order.kind == "goods":
                res = await self.client.goods_order(item_id=p["item_id"], quantity=p["quantity"],
                                                    external_id=order.external_id, expected_price=order.cost,
                                                    fields=p.get("fields") or None)
            else:  # account
                res = await self.client.order(product_id=p["product_id"], external_id=order.external_id,
                                              expected_price=order.cost)
        except PriceChanged as e:
            await self._refund(order, texts.REFUND_PRICE.format(price=e.current_price or "?"))
            return
        except InsufficientFunds:
            # Это ВАШ баланс в B2B, а не покупателя: покупателю возврат, вам — сигнал пополнить баланс.
            await self._refund(order, texts.REFUND_FUNDS)
            if self.admin_chat_id:
                await self.notify(self.admin_chat_id, texts.ADMIN_LOW_BALANCE.format(id=order.id), None)
            return
        except ApiError as e:
            if e.status >= 500 or e.status in (0, 429):
                # сеть/сервер не ответили даже после повторов: заказ мог и создаться. НЕ возвращаем деньги, а
                # оставляем 'paid' — следующий опрос повторит submit с тем же external_id.
                log.warning("order %s submit postponed: %s", order.id, e)
                return
            text = {"login_not_refillable": texts.REFUND_LOGIN, "out_of_stock": texts.REFUND_UNAVAILABLE,
                    "product_disabled": texts.REFUND_UNAVAILABLE, "goods_not_allowed": texts.REFUND_UNAVAILABLE,
                    "section_closed": texts.REFUND_UNAVAILABLE}.get(e.code)
            await self._refund(order, text or texts.REFUND_FAILED.format(reason=f" ({e.message})" if e.message else ""))
            return
        await self.db.set_state(order.id, "submitted", only_from=("paid",), api_id=res.get("id"))
        order = await self.db.get(order.id)  # type: ignore[assignment]
        await self._apply(order, res)

    # ---------- обновление статуса ----------
    async def refresh(self, order: Order) -> None:
        """Опрос и/или вебхук: берём актуальное состояние из API (вебхук — только подсказка)."""
        if order.outcome:
            return
        if order.state == "paid":
            return await self.submit(order)
        if order.state != "submitted" or order.api_id is None:
            return
        try:
            if order.kind == "steam_topup":
                res = await self.client.steam_topup_status(order.api_id)
            elif order.kind == "goods":
                res = await self.client.goods_order_status(order.api_id)
            else:
                res = await self.client.order_status(order.api_id)
        except ApiError as e:
            log.warning("refresh %s failed: %s", order.id, e)
            return
        await self._apply(order, res)

    async def on_webhook_event(self, event: dict) -> None:
        data = event.get("data") or {}
        ext = data.get("external_id")
        if not ext:
            return
        order = await self.db.by_external(ext)
        if order:
            await self.refresh(order)

    async def _apply(self, order: Order, res: dict) -> None:
        status = res.get("status")
        if order.kind == "goods" and res.get("action_required"):
            if not order.awaiting_code:
                await self.db.set_fields(order.id, awaiting_code=1)
                await self.notify(order.chat_id, "Для завершения нужен код подтверждения (из письма или от игры). "
                                  "Пришлите его одним сообщением.", None)
            return
        if order.awaiting_code and not res.get("action_required"):
            await self.db.set_fields(order.id, awaiting_code=0)
        if status == "completed":
            await self._deliver(order, res)
        elif status in ("failed", "refunded"):
            await self._refund(order, texts.REFUND_FAILED.format(reason=""))

    async def _deliver(self, order: Order, res: dict) -> None:
        if not await self.db.claim_outcome(order.id, "delivered"):
            return
        buttons = None
        try:
            if order.kind == "steam_topup":
                text = f"✅ Кошелёк Steam пополнен: {order.params['amount']} {order.params['currency']} для {order.params['login']}."
            elif order.kind == "goods":
                full = await self.client.goods_order_status(order.api_id)  # type: ignore[arg-type]  # коды — только здесь
                text = self._goods_text(order, full)
            else:
                full = await self.client.order_status(order.api_id)  # type: ignore[arg-type]
                cred = full.get("credentials") or {}
                text = (f"✅ {order.title}\nЛогин: {cred.get('login')}\nПароль: {cred.get('password')}\n\n"
                        f"{cred.get('instruction', '')}")
                buttons = [("🔑 Код Steam Guard", f"guard:{order.id}")]
            await self.notify(order.chat_id, text, buttons)
        except Exception:
            await self.db.release_outcome(order.id, "submitted")  # не доставили — повторим при следующем опросе
            raise

    @staticmethod
    def _goods_text(order: Order, full: dict) -> str:
        codes = full.get("codes") or []
        if not codes:
            return f"✅ {order.title}: зачислено."
        lines = []
        for c in codes:
            line = c.get("code", "")
            if c.get("pin"):
                line += f"  PIN: {c['pin']}"
            lines.append(line)
        extra = ""
        if full.get("refunded"):
            extra = "\n\nВыдано не всё — за недостающее деньги вернём отдельно."
        return f"✅ {order.title}\n" + "\n".join(lines) + extra

    async def _refund(self, order: Order, text: str) -> None:
        if not await self.db.claim_outcome(order.id, "refunded"):
            return
        try:
            await self.payments.refund(order)
            await self.notify(order.chat_id, "❌ " + text, None)
        except Exception:
            await self.db.release_outcome(order.id, order.state)
            raise

    # ---------- коды ----------
    async def send_confirmation_code(self, order: Order, code: str) -> str:
        try:
            await self.client.goods_confirmation_code(order.api_id, code)  # type: ignore[arg-type]
        except ApiError as e:
            return f"Код не принят: {e.message or e.code}"
        return "Код отправлен, ждём зачисления."

    async def guard_code(self, order: Order) -> str:
        try:
            res = await self.client.guard_code(order.api_id)  # type: ignore[arg-type]
        except ApiError as e:
            return {"guard_limit": "Лимит кодов по этому заказу исчерпан."}.get(e.code, f"Не вышло: {e.message or e.code}")
        if res.get("code"):
            return f"Код Steam Guard: {res['code']}\nОн живёт около 30 секунд."
        return "Оператор готовит код, нажмите кнопку ещё раз через несколько секунд."
