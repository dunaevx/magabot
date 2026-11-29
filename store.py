"""Хранилище Маги: премиум-доступ и платежи Telegram Stars.

Postgres (если задан DATABASE_URL) или SQLite-файл. Таблицы с префиксом maga_,
чтобы не пересекаться с другими ботами в той же базе.
"""
import asyncio
import logging
import re
import sqlite3
import time

log = logging.getLogger("magabot.store")

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS maga_premium (
        kind TEXT NOT NULL, target_id BIGINT NOT NULL, until_ts BIGINT NOT NULL,
        PRIMARY KEY (kind, target_id))""",
    """CREATE TABLE IF NOT EXISTS maga_payments (
        charge_id TEXT PRIMARY KEY, user_id BIGINT NOT NULL, kind TEXT NOT NULL, target_id BIGINT NOT NULL,
        amount INTEGER NOT NULL, days INTEGER NOT NULL, created_ts BIGINT NOT NULL,
        refunded INTEGER NOT NULL DEFAULT 0)""",
]
PG_ATTEMPTS = 20
PG_RETRY_DELAY = 3


class Store:
    def __init__(self, database_url: str | None, sqlite_path: str = "magabot.db"):
        self.database_url = database_url or ""
        self.sqlite_path = sqlite_path
        self.pg = None
        self.sqlite: sqlite3.Connection | None = None
        self._lock = asyncio.Lock()

    @property
    def kind(self) -> str:
        return "postgres" if self.pg else "sqlite"

    async def init(self) -> None:
        if self.database_url.startswith(("postgres://", "postgresql://")):
            import asyncpg
            # Бесплатный Postgres на Railway засыпает и просыпается несколько секунд
            for attempt in range(1, PG_ATTEMPTS + 1):
                try:
                    self.pg = await asyncpg.create_pool(self.database_url, min_size=0, max_size=3)
                    break
                except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as e:
                    if attempt == PG_ATTEMPTS:
                        raise
                    log.info("Postgres недоступен (%s), попытка %s/%s", e, attempt, PG_ATTEMPTS)
                    await asyncio.sleep(PG_RETRY_DELAY)
        else:
            self.sqlite = sqlite3.connect(self.sqlite_path, check_same_thread=False)
            self.sqlite.row_factory = sqlite3.Row
        for stmt in SCHEMA:
            await self._run(stmt)
        log.info("Хранилище: %s", self.kind)

    async def close(self) -> None:
        if self.pg:
            await self.pg.close()
        if self.sqlite:
            self.sqlite.close()

    @staticmethod
    def _pg_sql(sql: str) -> str:
        counter = iter(range(1, 1000))
        return re.sub(r"\?", lambda _: f"${next(counter)}", sql)

    async def _run(self, sql: str, *args, fetch: bool = False):
        if self.pg:
            import asyncpg
            for attempt in range(1, PG_ATTEMPTS + 1):
                try:
                    if fetch:
                        return [dict(r) for r in await self.pg.fetch(self._pg_sql(sql), *args)]
                    await self.pg.execute(self._pg_sql(sql), *args)
                    return None
                except (OSError, asyncpg.PostgresConnectionError, asyncpg.CannotConnectNowError,
                        asyncpg.InterfaceError) as e:
                    if attempt == PG_ATTEMPTS:
                        raise
                    log.info("Повтор запроса к Postgres (%s)", e)
                    await asyncio.sleep(PG_RETRY_DELAY)
        async with self._lock:
            return await asyncio.to_thread(self._sqlite_run, sql, args, fetch)

    def _sqlite_run(self, sql: str, args: tuple, fetch: bool):
        cur = self.sqlite.execute(sql, args)
        rows = [dict(r) for r in cur.fetchall()] if fetch else None
        self.sqlite.commit()
        return rows

    # ---- премиум ----

    async def premium_until(self, kind: str, target_id: int) -> int:
        rows = await self._run("SELECT until_ts FROM maga_premium WHERE kind = ? AND target_id = ?",
                               kind, target_id, fetch=True)
        return int(rows[0]["until_ts"]) if rows else 0

    async def extend_premium(self, kind: str, target_id: int, days: int) -> int:
        """Продлевает доступ (от текущего конца или от сейчас) и возвращает новый конец."""
        now = int(time.time())
        until = max(now, await self.premium_until(kind, target_id)) + days * 86400
        await self._run(
            "INSERT INTO maga_premium (kind, target_id, until_ts) VALUES (?, ?, ?) "
            "ON CONFLICT (kind, target_id) DO UPDATE SET until_ts = excluded.until_ts",
            kind, target_id, until)
        return until

    # ---- платежи ----

    async def record_payment(self, charge_id: str, user_id: int, kind: str, target_id: int,
                             amount: int, days: int) -> bool:
        """False — такой платёж уже записан (Telegram прислал повтор)."""
        if await self._run("SELECT 1 FROM maga_payments WHERE charge_id = ?", charge_id, fetch=True):
            return False
        await self._run(
            "INSERT INTO maga_payments (charge_id, user_id, kind, target_id, amount, days, created_ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            charge_id, user_id, kind, target_id, amount, days, int(time.time()))
        return True

    async def get_payment(self, charge_id: str) -> dict | None:
        rows = await self._run("SELECT * FROM maga_payments WHERE charge_id = ?", charge_id, fetch=True)
        return rows[0] if rows else None

    async def mark_refunded(self, charge_id: str) -> None:
        await self._run("UPDATE maga_payments SET refunded = 1 WHERE charge_id = ?", charge_id)
        pay = await self.get_payment(charge_id)
        if pay:
            until = await self.premium_until(pay["kind"], pay["target_id"])
            new_until = max(int(time.time()), until - int(pay["days"]) * 86400)
            await self._run("UPDATE maga_premium SET until_ts = ? WHERE kind = ? AND target_id = ?",
                            new_until, pay["kind"], pay["target_id"])

    async def stats(self) -> dict:
        now = int(time.time())
        pays = await self._run("SELECT COUNT(*) AS n, COALESCE(SUM(amount), 0) AS stars FROM maga_payments "
                               "WHERE refunded = 0", fetch=True)
        active = await self._run("SELECT kind, COUNT(*) AS n FROM maga_premium WHERE until_ts > ? GROUP BY kind",
                                 now, fetch=True)
        return {"payments": int(pays[0]["n"]), "stars": int(pays[0]["stars"]),
                "active": {r["kind"]: int(r["n"]) for r in active}}
