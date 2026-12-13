"""Диалоги Telegram (aiogram 3). Три сценария:

* «Пополнить Steam»   — логин → валюта → сумма → расчёт (quote) → оплата → пополнение;
* «Донаты и ключи»    — поиск в каталоге → поля (ID игрока) → проверка ID → оплата → заказ → коды/зачисление;
* «Аккаунты Steam»    — поиск → оплата → логин/пароль и код Steam Guard (работает и с тестовым ключом).

Документация API: https://b2b.playgate.store/docs
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from . import texts
from .client import ApiError, PlayGateClient
from .config import Settings
from .payments import PaymentProvider
from .pricing import buyer_price, money
from .service import OrderService
from .storage import Storage


class SteamFlow(StatesGroup):
    login = State()
    currency = State()
    amount = State()


class GoodsFlow(StatesGroup):
    search = State()
    field = State()
    quantity = State()


class AccountFlow(StatesGroup):
    search = State()


SANDBOX_MSG = "С тестовым ключом этот раздел недоступен (нужен боевой ключ). Попробуйте «Аккаунты Steam»."


def kb(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in r] for r in rows])


MENU = kb([[("💳 Пополнить Steam", "m:steam")], [("🎮 Донаты и ключи", "m:goods")],
           [("🧾 Аккаунты Steam", "m:acc")], [("📋 Мои заказы", "m:orders")]])


def build_router(settings: Settings, client: PlayGateClient, db: Storage, payments: PaymentProvider,
                 service: OrderService) -> Router:
    r = Router()

    @r.message.outer_middleware()
    async def allow(handler, event: Message, data):
        if settings.allowed_user_ids and (event.from_user is None or event.from_user.id not in settings.allowed_user_ids):
            return None
        return await handler(event, data)

    @r.callback_query.outer_middleware()
    async def allow_cb(handler, event: CallbackQuery, data):
        if settings.allowed_user_ids and event.from_user.id not in settings.allowed_user_ids:
            return None
        return await handler(event, data)

    async def show_invoice(m: Message, order) -> None:
        inv = await payments.create_invoice(order)
        text = f"{order.title}\nК оплате: {order.price} USDT\n\n{inv.text}"
        markup = None
        if inv.manual_confirm:
            markup = kb([[("✅ Оплатить (демо)", f"pay:{order.id}")]])
        elif inv.url:
            markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Перейти к оплате", url=inv.url)]])
        await m.answer(text, reply_markup=markup)

    # ---------- меню ----------
    @r.message(CommandStart())
    async def start(m: Message, state: FSMContext):
        await state.clear()
        await m.answer(texts.WELCOME + (texts.SANDBOX_NOTE if settings.sandbox else ""), reply_markup=MENU)

    @r.message(Command("cancel"))
    async def cancel(m: Message, state: FSMContext):
        await state.clear()
        await m.answer("Отменено.", reply_markup=MENU)

    @r.callback_query(F.data == "m:orders")
    async def orders(c: CallbackQuery):
        items = await db.recent(c.from_user.id)
        lines = [f"#{o.id} {o.title} — {o.price} USDT — " + {"delivered": "выдан", "refunded": "возврат"}.get(o.outcome or "", "в работе")
                 for o in items]
        await c.message.answer("\n".join(lines) or "Заказов пока нет.")
        await c.answer()

    @r.callback_query(F.data.startswith("pay:"))
    async def pay(c: CallbackQuery):
        order = await db.get(int(c.data.split(":")[1]))
        if not order or order.chat_id != c.from_user.id:
            return await c.answer()
        await c.answer("Оплачено (демо)")
        await service.on_payment_confirmed(order.id)
        await c.message.answer("Оплата получена, оформляю заказ…")

    @r.callback_query(F.data.startswith("guard:"))
    async def guard(c: CallbackQuery):
        order = await db.get(int(c.data.split(":")[1]))
        if not order or order.chat_id != c.from_user.id:
            return await c.answer()
        await c.message.answer(await service.guard_code(order))
        await c.answer()

    # ---------- пополнение Steam ----------
    @r.callback_query(F.data == "m:steam")
    async def steam_start(c: CallbackQuery, state: FSMContext):
        try:
            info = await client.steam_info()
        except ApiError as e:
            await c.message.answer(SANDBOX_MSG if e.code == "sandbox_unsupported" else f"Пополнение сейчас недоступно ({e.code}).")
            return await c.answer()
        if not info.get("available"):
            await c.message.answer("Пополнение Steam сейчас выключено, попробуйте позже.")
            return await c.answer()
        await state.set_state(SteamFlow.login)
        await state.update_data(currencies=info.get("currencies", []), min=info.get("min_usdt"), max=info.get("max_usdt"))
        await c.message.answer("Пришлите ЛОГИН входа в Steam (не имя профиля). /cancel — отмена.")
        await c.answer()

    @r.message(SteamFlow.login)
    async def steam_login(m: Message, state: FSMContext):
        login = (m.text or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.\-]{2,64}", login):
            return await m.answer("Логин — латиница, цифры, _ . -  Попробуйте ещё раз.")
        data = await state.get_data()
        await state.update_data(login=login)
        await state.set_state(SteamFlow.currency)
        await m.answer("Валюта кошелька Steam:", reply_markup=kb([[(cur, f"cur:{cur}") for cur in data["currencies"]]]))

    @r.callback_query(SteamFlow.currency, F.data.startswith("cur:"))
    async def steam_currency(c: CallbackQuery, state: FSMContext):
        await state.update_data(currency=c.data.split(":")[1])
        await state.set_state(SteamFlow.amount)
        await c.message.answer("Сколько зачислить на кошелёк (число в этой валюте)?")
        await c.answer()

    @r.message(SteamFlow.amount)
    async def steam_amount(m: Message, state: FSMContext):
        data = await state.get_data()
        try:
            amount = Decimal((m.text or "").replace(",", ".").strip())
            if amount <= 0:
                raise InvalidOperation
        except InvalidOperation:
            return await m.answer("Нужно число, например 1000.")
        amount_s = format(amount.normalize(), "f")
        try:
            q = await client.steam_quote(amount_s, data["currency"])
        except ApiError as e:
            if e.code == "amount_out_of_range":
                return await m.answer("Сумма вне допустимых пределов, попробуйте другую.")
            await state.clear()
            return await m.answer(f"Не удалось рассчитать: {e.message or e.code}")
        await state.clear()
        cost = Decimal(q["price"])
        order = await db.create(
            chat_id=m.from_user.id, kind="steam_topup", title=f"Steam {amount_s} {data['currency']} → {data['login']}",
            cost=str(cost), price=str(buyer_price(cost, settings.markup_percent)),
            params={"login": data["login"], "amount": amount_s, "currency": data["currency"]})
        await show_invoice(m, order)

    # ---------- донаты и ключи ----------
    @r.callback_query(F.data == "m:goods")
    async def goods_start(c: CallbackQuery, state: FSMContext):
        await state.set_state(GoodsFlow.search)
        await c.message.answer("Что ищем? Например: «free fire», «telegram stars», «xbox gift card». /cancel — отмена.")
        await c.answer()

    @r.message(GoodsFlow.search)
    async def goods_search(m: Message, state: FSMContext):
        try:
            res = await client.goods(q=(m.text or "").strip(), limit=8, sort="price_asc")
        except ApiError as e:
            return await m.answer(SANDBOX_MSG if e.code == "sandbox_unsupported" else f"Каталог недоступен: {e.message or e.code}")
        items = [i for i in res.get("items", []) if i.get("stock", 0) > 0]
        if not items:
            return await m.answer("Ничего не нашлось. Попробуйте другой запрос.")
        await state.update_data(found={str(i["id"]): i for i in items})
        await m.answer("Выберите:", reply_markup=kb([[(f"{i['title']} — {buyer_price(Decimal(i['price']), settings.markup_percent)}$", f"g:{i['id']}")] for i in items]))

    @r.callback_query(GoodsFlow.search, F.data.startswith("g:"))
    async def goods_pick(c: CallbackQuery, state: FSMContext):
        item = (await state.get_data())["found"].get(c.data.split(":")[1])
        if not item:
            return await c.answer()
        await state.update_data(item=item, fields={}, field_idx=0, quantity=int(item.get("min_quantity", 1)))
        if item.get("note"):
            await c.message.answer(item["note"])
        await c.answer()
        await ask_next(c.message, state)

    async def ask_next(m: Message, state: FSMContext) -> None:
        data = await state.get_data()
        item = data["item"]
        fields = item.get("fields") or []
        idx = data["field_idx"]
        if idx < len(fields):
            f = fields[idx]
            if f.get("type") == "secret":  # пароли покупателей: примера для них здесь нет — см. README
                await state.clear()
                return await m.answer("Эта позиция требует пароль от аккаунта покупателя — в примере не поддерживается.")
            await state.set_state(GoodsFlow.field)
            if f.get("type") == "select":
                return await m.answer(f"{f['label']}:", reply_markup=kb([[(o["label"], f"opt:{o['value']}")] for o in f["options"]]))
            return await m.answer(f"{f['label']}:")
        if int(item.get("max_quantity", 1)) > int(item.get("min_quantity", 1)) and "qty_done" not in data:
            await state.set_state(GoodsFlow.quantity)
            return await m.answer(f"Сколько штук? От {item['min_quantity']} до {item['max_quantity']}.")
        await confirm_goods(m, state)

    async def take_field(m: Message, state: FSMContext, value: str) -> None:
        data = await state.get_data()
        f = data["item"]["fields"][data["field_idx"]]
        fields = {**data["fields"], f["key"]: value}
        await state.update_data(fields=fields, field_idx=data["field_idx"] + 1)
        # Проверка ID игрока — только подсказка, покупку не блокирует (см. docs: POST /goods/validate)
        if data["item"].get("validates_player") and data["field_idx"] + 1 == len(data["item"]["fields"]):
            try:
                v = await client.goods_validate(data["item"]["id"], fields)
                if v.get("status") == "invalid":
                    await state.update_data(fields={}, field_idx=0)
                    await m.answer("Такого ID нет. Введите заново.")
                    return await ask_next(m, state)
                if v.get("status") == "valid":
                    await m.answer(f"Игрок найден: {v.get('player_name', '—')}")
            except ApiError:
                pass
        await ask_next(m, state)

    @r.message(GoodsFlow.field)
    async def goods_field(m: Message, state: FSMContext):
        await take_field(m, state, (m.text or "").strip())

    @r.callback_query(GoodsFlow.field, F.data.startswith("opt:"))
    async def goods_field_opt(c: CallbackQuery, state: FSMContext):
        await c.answer()
        await take_field(c.message, state, c.data[4:])

    @r.message(GoodsFlow.quantity)
    async def goods_qty(m: Message, state: FSMContext):
        item = (await state.get_data())["item"]
        try:
            q = int((m.text or "").strip())
        except ValueError:
            return await m.answer("Нужно целое число.")
        if not int(item["min_quantity"]) <= q <= int(item["max_quantity"]):
            return await m.answer(f"От {item['min_quantity']} до {item['max_quantity']}.")
        await state.update_data(quantity=q, qty_done=True)
        await confirm_goods(m, state)

    async def confirm_goods(m: Message, state: FSMContext) -> None:
        data = await state.get_data()
        item, qty = data["item"], data["quantity"]
        cost = money(Decimal(item["price"]) * qty)  # expected_price = сумма заказа целиком
        await state.clear()
        order = await db.create(
            chat_id=m.chat.id, kind="goods", title=f"{item['title']} × {qty}", cost=str(cost),
            price=str(buyer_price(cost, settings.markup_percent)),
            params={"item_id": item["id"], "quantity": qty, "fields": data["fields"]})
        await show_invoice(m, order)

    # ---------- аккаунты Steam ----------
    @r.callback_query(F.data == "m:acc")
    async def acc_start(c: CallbackQuery, state: FSMContext):
        await state.set_state(AccountFlow.search)
        await c.message.answer("Название игры? /cancel — отмена.")
        await c.answer()

    @r.message(AccountFlow.search)
    async def acc_search(m: Message, state: FSMContext):
        try:
            res = await client.catalog(q=(m.text or "").strip())
        except ApiError as e:
            return await m.answer(f"Каталог недоступен: {e.message or e.code}")
        items = [i for i in res.get("items", []) if i.get("in_stock")][:8]
        if not items:
            return await m.answer("Нет в наличии. Попробуйте другое название.")
        await state.update_data(found={str(i["product_id"]): i for i in items})
        await m.answer("Выберите:", reply_markup=kb([[(f"{i['game']} {i.get('edition','')} — {buyer_price(Decimal(i['price']), settings.markup_percent)}$", f"a:{i['product_id']}")] for i in items]))

    @r.callback_query(AccountFlow.search, F.data.startswith("a:"))
    async def acc_pick(c: CallbackQuery, state: FSMContext):
        item = (await state.get_data())["found"].get(c.data.split(":")[1])
        await state.clear()
        if not item:
            return await c.answer()
        cost = Decimal(item["price"])
        order = await db.create(
            chat_id=c.from_user.id, kind="account", title=f"{item['game']} {item.get('edition', '')}".strip(),
            cost=str(cost), price=str(buyer_price(cost, settings.markup_percent)), params={"product_id": item["product_id"]})
        await c.answer()
        await show_invoice(c.message, order)

    # ---------- код подтверждения (Supercell и др.): любой текст без активного диалога ----------
    @r.message(F.text, ~F.text.startswith("/"))
    async def maybe_code(m: Message):
        order = await db.awaiting_code(m.from_user.id)
        if order:
            await m.answer(await service.send_confirmation_code(order, (m.text or "").strip()))
        else:
            await m.answer("Выберите действие:", reply_markup=MENU)

    return r
