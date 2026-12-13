"""ПРИЁМ ОПЛАТЫ ОТ ПОКУПАТЕЛЯ — ЗАГЛУШКА / BUYER PAYMENT — PLACEHOLDER.

Здесь нет реальных платёжек, и это сделано намеренно. Подключите свою кассу так:

1. Реализуйте класс с методами ``create_invoice`` и ``refund`` (см. ``PaymentProvider``).
2. ``create_invoice`` вернёт ссылку/реквизиты, которые бот покажет покупателю.
3. Когда касса сообщит об оплате (её вебхук, колбэк или опрос), вызовите
   ``service.on_payment_confirmed(order.id)`` — бот сам создаст заказ в PlayGate B2B и выдаст товар.
4. ``refund`` вызывается, когда заказ не удалось выполнить (деньги за него у вас на балансе B2B уже не списаны
   или вернулись) — верните деньги покупателю.
5. Зарегистрируйте класс в ``get_provider`` и укажите его имя в ``PAYMENT_PROVIDER``.

Why payment goes first: the B2B API charges your prepaid balance immediately, so the bot takes the buyer's money
before it calls the API. If anything fails, ``refund`` gives it back.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .config import Settings
from .storage import Order


@dataclass
class Invoice:
    text: str                 # что показать покупателю
    url: str | None = None    # ссылка на оплату, если есть
    manual_confirm: bool = False  # True только у демо: кнопка «Оплатить (демо)» подтверждает сразу


class PaymentProvider(Protocol):
    async def create_invoice(self, order: Order) -> Invoice: ...
    async def refund(self, order: Order) -> None: ...


class DemoPayments:
    """Деньги НЕ берёт. Только для проверки сценария на тестовом ключе."""

    async def create_invoice(self, order: Order) -> Invoice:
        return Invoice(
            text=f"Демо-режим: деньги не списываются. К оплате было бы {order.price} USDT.",
            manual_confirm=True)

    async def refund(self, order: Order) -> None:
        return None  # демо: возвращать нечего


def get_provider(settings: Settings) -> PaymentProvider:
    if settings.payment_provider == "demo":
        if not settings.sandbox and not settings.allow_demo_with_live_key:
            raise SystemExit(
                "PAYMENT_PROVIDER=demo с БОЕВЫМ ключом выдаст товары за ваш счёт без оплаты покупателя. "
                "Подключите кассу в bot/payments.py или поставьте ALLOW_DEMO_WITH_LIVE_KEY=1, если это осознанно.\n"
                "Demo payments with a LIVE key would give goods away at your own expense.")
        return DemoPayments()
    # Сюда добавьте свою кассу / register your own provider here:
    # if settings.payment_provider == "mycashbox": return MyCashbox(...)
    raise SystemExit(f"Неизвестный PAYMENT_PROVIDER={settings.payment_provider!r}")
