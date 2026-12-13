"""Локальное хранилище заказов бота (SQLite). Пароли и коды выдачи здесь НЕ хранятся — их берём из API в момент выдачи.

Состояние нашего заказа ``state``:
  new        создан, ждёт оплаты покупателя
  paid       покупатель оплатил, в API ещё не отправлено
  submitted  заказ создан в API, ждём результата
  closed     завершён: ``outcome`` = delivered | refunded
``outcome`` ставится ровно один раз (UPDATE ... WHERE outcome IS NULL) — так выдача и возврат не дублируются,
даже если вебхук и опрос сработали одновременно.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  external_id TEXT NOT NULL UNIQUE,
  chat_id INTEGER NOT NULL,
  kind TEXT NOT NULL,              -- steam_topup | goods | account
  title TEXT NOT NULL,
  cost TEXT NOT NULL,              -- сколько спишет PlayGate B2B (expected_price)
  price TEXT NOT NULL,             -- сколько платит покупатель
  params TEXT NOT NULL,            -- параметры запроса к API (JSON)
  state TEXT NOT NULL DEFAULT 'new',
  outcome TEXT,
  api_id INTEGER,
  awaiting_code INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS orders_open ON orders(state, outcome);
CREATE TABLE IF NOT EXISTS events (event_id TEXT PRIMARY KEY, seen_at INTEGER NOT NULL);
"""


@dataclass
class Order:
    id: int
    external_id: str
    chat_id: int
    kind: str
    title: str
    cost: str
    price: str
    params: dict = field(default_factory=dict)
    state: str = "new"
    outcome: str | None = None
    api_id: int | None = None
    awaiting_code: bool = False
    note: str = ""
    created_at: int = 0


def _row(r: sqlite3.Row) -> Order:
    d = dict(r)
    d["params"] = json.loads(d["params"])
    d["awaiting_code"] = bool(d["awaiting_code"])
    return Order(**d)


class Storage:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        self._lock = asyncio.Lock()

    async def _run(self, sql: str, args: tuple = (), *, many: bool = False):
        async with self._lock:
            cur = await asyncio.to_thread(self._exec, sql, args)
            return cur

    def _exec(self, sql: str, args: tuple):
        cur = self._db.execute(sql, args)
        self._db.commit()
        return cur.fetchall(), cur.rowcount, cur.lastrowid

    async def create(self, *, chat_id: int, kind: str, title: str, cost: str, price: str, params: dict) -> Order:
        # external_id создаётся ОДИН раз при создании заказа и никогда не меняется:
        # любой повтор запроса к API идёт с ним же — это и есть защита от двойного списания.
        ext = f"tg-{uuid.uuid4().hex[:20]}"
        _, _, rid = await self._run(
            "INSERT INTO orders(external_id,chat_id,kind,title,cost,price,params,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (ext, chat_id, kind, title, cost, price, json.dumps(params, ensure_ascii=False), int(time.time())))
        return (await self.get(rid))  # type: ignore[return-value]

    async def get(self, order_id: int) -> Order | None:
        rows, _, _ = await self._run("SELECT * FROM orders WHERE id=?", (order_id,))
        return _row(rows[0]) if rows else None

    async def by_external(self, external_id: str) -> Order | None:
        rows, _, _ = await self._run("SELECT * FROM orders WHERE external_id=?", (external_id,))
        return _row(rows[0]) if rows else None

    async def open_orders(self) -> list[Order]:
        rows, _, _ = await self._run("SELECT * FROM orders WHERE state IN ('paid','submitted') AND outcome IS NULL")
        return [_row(r) for r in rows]

    async def awaiting_code(self, chat_id: int) -> Order | None:
        rows, _, _ = await self._run(
            "SELECT * FROM orders WHERE chat_id=? AND awaiting_code=1 AND outcome IS NULL ORDER BY id DESC LIMIT 1",
            (chat_id,))
        return _row(rows[0]) if rows else None

    async def recent(self, chat_id: int, limit: int = 10) -> list[Order]:
        rows, _, _ = await self._run("SELECT * FROM orders WHERE chat_id=? AND state!='new' ORDER BY id DESC LIMIT ?",
                                     (chat_id, limit))
        return [_row(r) for r in rows]

    async def set_state(self, order_id: int, state: str, *, only_from: tuple[str, ...] | None = None, **cols) -> bool:
        """Меняет состояние; ``only_from`` — переход только из этих состояний (атомарно). True, если переход выполнен."""
        sets, args = ["state=?"], [state]
        for k, v in cols.items():
            sets.append(f"{k}=?")
            args.append(v)
        sql = f"UPDATE orders SET {', '.join(sets)} WHERE id=?"
        args.append(order_id)
        if only_from:
            sql += f" AND state IN ({','.join('?' * len(only_from))})"
            args.extend(only_from)
        _, n, _ = await self._run(sql, tuple(args))
        return n == 1

    async def set_fields(self, order_id: int, **cols) -> None:
        sets = ", ".join(f"{k}=?" for k in cols)
        await self._run(f"UPDATE orders SET {sets} WHERE id=?", (*cols.values(), order_id))

    async def claim_outcome(self, order_id: int, outcome: str) -> bool:
        """Один раз закрывает заказ (delivered/refunded). Второй вызов вернёт False."""
        _, n, _ = await self._run(
            "UPDATE orders SET outcome=?, state='closed', awaiting_code=0 WHERE id=? AND outcome IS NULL",
            (outcome, order_id))
        return n == 1

    async def release_outcome(self, order_id: int, state: str) -> None:
        """Откат claim_outcome, если отправить сообщение не удалось — повторим при следующем опросе."""
        await self._run("UPDATE orders SET outcome=NULL, state=? WHERE id=?", (state, order_id))

    async def event_seen(self, event_id: str) -> bool:
        rows, _, _ = await self._run("SELECT 1 FROM events WHERE event_id=?", (event_id,))
        return bool(rows)

    async def mark_event(self, event_id: str) -> None:
        await self._run("INSERT OR IGNORE INTO events(event_id, seen_at) VALUES(?,?)", (event_id, int(time.time())))
