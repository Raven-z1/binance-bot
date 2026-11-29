import asyncio
import time
from pathlib import Path

import aiosqlite

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS processed_events (
    event_id TEXT PRIMARY KEY,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    psid TEXT PRIMARY KEY,
    is_human_controlled INTEGER NOT NULL DEFAULT 0,
    handover_reason TEXT,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    psid TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('user', 'model')),
    content TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_psid_created ON messages(psid, created_at DESC);

CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    psid TEXT NOT NULL,
    name TEXT,
    phone TEXT NOT NULL,
    goal TEXT,
    preferred_time TEXT,
    raw_message TEXT,
    created_at INTEGER NOT NULL
);
"""


class Database:
    """Async SQLite persistence wrapper for deduplication, memory, handover state, and leads."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None
        # ponytail: single lock serializes writes on one shared connection for --workers 1
        self._lock = asyncio.Lock()
        self._last_prune_at: float = 0.0

    async def init(self) -> None:
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute("PRAGMA busy_timeout=5000;")
        await self._conn.executescript(SCHEMA_SQL)
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database not initialized")
        return self._conn

    async def health_check(self) -> None:
        """Verify SQLite read and write access without leaving extra rows."""
        now = int(time.time())
        async with self._lock:
            await self.conn.execute(
                "INSERT OR REPLACE INTO processed_events (event_id, created_at) VALUES (?, ?)",
                ("__healthcheck__", now),
            )
            async with self.conn.execute(
                "SELECT created_at FROM processed_events WHERE event_id = ?",
                ("__healthcheck__",),
            ) as cursor:
                row = await cursor.fetchone()
            await self.conn.execute(
                "DELETE FROM processed_events WHERE event_id = ?",
                ("__healthcheck__",),
            )
            await self.conn.commit()
        if row is None:
            raise RuntimeError("SQLite healthcheck readback failed")

    async def mark_processed_if_new(self, event_id: str) -> bool:
        """Record event_id if unseen; return True when new, False when duplicate."""
        now = int(time.time())
        async with self._lock:
            cursor = await self.conn.execute(
                "INSERT OR IGNORE INTO processed_events (event_id, created_at) VALUES (?, ?)",
                (event_id, now),
            )
            await self.conn.commit()
            return cursor.rowcount > 0

    async def is_human_controlled(self, psid: str) -> bool:
        async with self.conn.execute(
            "SELECT is_human_controlled FROM conversations WHERE psid = ?",
            (psid,),
        ) as cursor:
            row = await cursor.fetchone()
        return bool(row["is_human_controlled"]) if row else False

    async def set_human_controlled(
        self, psid: str, controlled: bool, reason: str | None = None
    ) -> None:
        now = int(time.time())
        flag = 1 if controlled else 0
        async with self._lock:
            await self.conn.execute(
                """
                INSERT INTO conversations (psid, is_human_controlled, handover_reason, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(psid) DO UPDATE SET
                    is_human_controlled = excluded.is_human_controlled,
                    handover_reason = CASE
                        WHEN excluded.is_human_controlled = 1 THEN excluded.handover_reason
                        ELSE NULL
                    END,
                    updated_at = excluded.updated_at
                """,
                (psid, flag, reason if controlled else None, now),
            )
            await self.conn.commit()

    async def add_message(self, psid: str, role: str, content: str) -> None:
        now = int(time.time())
        async with self._lock:
            await self.conn.execute(
                "INSERT INTO messages (psid, role, content, created_at) VALUES (?, ?, ?, ?)",
                (psid, role, content, now),
            )
            await self.conn.commit()

    async def get_recent_history(self, psid: str, limit: int = 8) -> list[dict[str, str]]:
        async with self.conn.execute(
            """
            SELECT role, content
            FROM messages
            WHERE psid = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (psid, limit),
        ) as cursor:
            rows = await cursor.fetchall()
        return [{"role": row["role"], "content": row["content"]} for row in reversed(rows)]

    async def upsert_lead(
        self,
        psid: str,
        name: str | None,
        phone: str,
        goal: str | None,
        preferred_time: str | None,
        raw_message: str,
    ) -> None:
        now = int(time.time())
        async with self._lock:
            async with self.conn.execute(
                "SELECT id FROM leads WHERE psid = ? ORDER BY id DESC LIMIT 1",
                (psid,),
            ) as cursor:
                existing = await cursor.fetchone()

            if existing is not None:
                await self.conn.execute(
                    """
                    UPDATE leads
                    SET name = COALESCE(NULLIF(?, ''), name),
                        phone = ?,
                        goal = COALESCE(NULLIF(?, ''), goal),
                        preferred_time = COALESCE(NULLIF(?, ''), preferred_time),
                        raw_message = ?,
                        created_at = ?
                    WHERE id = ?
                    """,
                    (name, phone, goal, preferred_time, raw_message, now, existing["id"]),
                )
            else:
                await self.conn.execute(
                    """
                    INSERT INTO leads (psid, name, phone, goal, preferred_time, raw_message, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (psid, name, phone, goal, preferred_time, raw_message, now),
                )
            await self.conn.commit()

    async def get_lead(self, psid: str) -> dict | None:
        async with self.conn.execute(
            "SELECT * FROM leads WHERE psid = ? ORDER BY id DESC LIMIT 1",
            (psid,),
        ) as cursor:
            row = await cursor.fetchone()
        return dict(row) if row else None

    async def prune_old_records(self, days: int = 30) -> None:
        cutoff = int(time.time()) - days * 86400
        async with self._lock:
            await self.conn.execute("DELETE FROM messages WHERE created_at < ?", (cutoff,))
            await self.conn.execute("DELETE FROM processed_events WHERE created_at < ?", (cutoff,))
            await self.conn.commit()

    async def maybe_prune_old_data(self, days: int = 30) -> None:
        """Run lightweight pruning at most once per hour."""
        now = time.monotonic()
        if now - self._last_prune_at < 3600:
            return
        self._last_prune_at = now
        await self.prune_old_records(days=days)
