"""Async SQLite schema and helpers. All access is serialised through one lock."""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS users_xp (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    xp INTEGER NOT NULL DEFAULT 0, messages INTEGER NOT NULL DEFAULT 0,
    last_xp_at REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id));
CREATE TABLE IF NOT EXISTS warnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL, reason TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS warning_revocations (
    warning_id INTEGER PRIMARY KEY REFERENCES warnings(id), moderator_id INTEGER NOT NULL,
    reason TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS mod_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL, note TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS faq (
    id INTEGER PRIMARY KEY AUTOINCREMENT, question TEXT NOT NULL,
    normalized TEXT NOT NULL UNIQUE, answer TEXT NOT NULL,
    created_by INTEGER NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS qna_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, question TEXT NOT NULL,
    normalized TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    channel_id INTEGER, category TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
    created_at REAL NOT NULL, closed_at REAL, closed_by INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_ticket
    ON tickets (guild_id, user_id, category) WHERE status = 'open';
CREATE TABLE IF NOT EXISTS giveaways (
    id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
    message_id INTEGER UNIQUE, host_id INTEGER NOT NULL, prize TEXT NOT NULL, winners INTEGER NOT NULL,
    weighted INTEGER NOT NULL DEFAULT 0, ends_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'active', winner_ids TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS giveaway_entries (
    giveaway_id INTEGER NOT NULL REFERENCES giveaways(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL, PRIMARY KEY (giveaway_id, user_id));
CREATE TABLE IF NOT EXISTS outlast_seasons (
    id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, number INTEGER NOT NULL,
    name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active', winner_id INTEGER,
    created_at REAL NOT NULL, ended_at REAL, UNIQUE (guild_id, number));
CREATE UNIQUE INDEX IF NOT EXISTS one_active_season
    ON outlast_seasons (guild_id) WHERE status = 'active';
CREATE TABLE IF NOT EXISTS outlast_applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT, season_id INTEGER NOT NULL REFERENCES outlast_seasons(id),
    user_id INTEGER NOT NULL, ign TEXT NOT NULL, timezone TEXT NOT NULL, availability TEXT NOT NULL,
    recording TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', reviewed_by INTEGER,
    created_at REAL NOT NULL, UNIQUE (season_id, user_id));
CREATE TABLE IF NOT EXISTS outlast_decisions (
    application_id INTEGER NOT NULL REFERENCES outlast_applications(id),
    status TEXT NOT NULL, reviewer INTEGER NOT NULL, message TEXT NOT NULL, created_at REAL NOT NULL,
    PRIMARY KEY(application_id, status));
CREATE TABLE IF NOT EXISTS outlast_history (
    application_id INTEGER NOT NULL REFERENCES outlast_applications(id),
    status TEXT NOT NULL, reviewer INTEGER NOT NULL, message TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS outlast_contestants (
    id INTEGER PRIMARY KEY AUTOINCREMENT, season_id INTEGER NOT NULL REFERENCES outlast_seasons(id),
    user_id INTEGER NOT NULL, ign TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'alive',
    eliminated_episode INTEGER, joined_at REAL NOT NULL, UNIQUE (season_id, user_id));
CREATE TABLE IF NOT EXISTS outlast_episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, season_id INTEGER NOT NULL REFERENCES outlast_seasons(id),
    number INTEGER NOT NULL, challenge TEXT NOT NULL, twist TEXT NOT NULL,
    player_a INTEGER NOT NULL, player_b INTEGER NOT NULL, form_url TEXT NOT NULL,
    channel_id INTEGER NOT NULL, message_id INTEGER, ends_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'open', eliminated_id INTEGER, UNIQUE (season_id, number));
CREATE TABLE IF NOT EXISTS outlast_votes (
    episode_id INTEGER NOT NULL REFERENCES outlast_episodes(id), voter_id INTEGER NOT NULL,
    contestant_id INTEGER NOT NULL, created_at REAL NOT NULL,
    PRIMARY KEY (episode_id, voter_id));
CREATE TABLE IF NOT EXISTS outlast_advantages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    season_id INTEGER NOT NULL REFERENCES outlast_seasons(id), advantage TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'held', created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS bot_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()
        self.ticket_lock = asyncio.Lock()

    async def connect(self) -> None:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path, isolation_level=None)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._conn.executescript(SCHEMA)

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    # ── primitives ───────────────────────────────────────────
    async def execute(self, sql: str, *params) -> tuple[int, int]:
        """Returns (lastrowid, rowcount)."""
        async with self._lock:
            async with self._conn.execute(sql, params) as cur:
                return cur.lastrowid, cur.rowcount

    async def one(self, sql: str, *params):
        async with self._lock:
            async with self._conn.execute(sql, params) as cur:
                return await cur.fetchone()

    async def all(self, sql: str, *params) -> list:
        async with self._lock:
            async with self._conn.execute(sql, params) as cur:
                return list(await cur.fetchall())

    @asynccontextmanager
    async def transaction(self):
        """Yields the raw connection. Do not call other Database methods inside."""
        async with self._lock:
            await self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                await self._conn.execute("ROLLBACK")
                raise
            else:
                await self._conn.execute("COMMIT")

    # ── bot_state ────────────────────────────────────────────
    async def get_state(self, key: str, default=None):
        row = await self.one("SELECT value FROM bot_state WHERE key=?", key)
        return json.loads(row["value"]) if row else default

    async def set_state(self, key: str, value) -> None:
        await self.execute(
            "INSERT INTO bot_state VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            key, json.dumps(value))

    # ── XP ───────────────────────────────────────────────────
    async def add_xp(self, guild_id: int, user_id: int, amount: int, cooldown: int = 60):
        """Returns (old_xp, new_xp), or None while on cooldown."""
        now = time.time()
        async with self.transaction() as db:
            async with db.execute("SELECT xp, last_xp_at FROM users_xp WHERE guild_id=? AND user_id=?",
                                  (guild_id, user_id)) as cur:
                row = await cur.fetchone()
            old, last = (row["xp"], row["last_xp_at"]) if row else (0, 0.0)
            if now - last < cooldown:
                return None
            await db.execute(
                "INSERT INTO users_xp VALUES (?,?,?,1,?) ON CONFLICT(guild_id,user_id) DO UPDATE SET "
                "xp=xp+excluded.xp, messages=messages+1, last_xp_at=excluded.last_xp_at",
                (guild_id, user_id, amount, now))
        return old, old + amount

    async def get_xp(self, guild_id: int, user_id: int) -> int:
        row = await self.one("SELECT xp FROM users_xp WHERE guild_id=? AND user_id=?", guild_id, user_id)
        return row["xp"] if row else 0

    async def rank_of(self, guild_id: int, xp: int) -> int:
        row = await self.one("SELECT COUNT(*)+1 AS r FROM users_xp WHERE guild_id=? AND xp>?", guild_id, xp)
        return row["r"]

    async def top_xp(self, guild_id: int, limit: int = 10) -> list:
        return await self.all("SELECT user_id, xp FROM users_xp WHERE guild_id=? ORDER BY xp DESC LIMIT ?",
                              guild_id, limit)

    # ── warnings ─────────────────────────────────────────────
    async def add_warning(self, guild_id, user_id, moderator_id, reason) -> int:
        row_id, _ = await self.execute(
            "INSERT INTO warnings (guild_id,user_id,moderator_id,reason,created_at) VALUES (?,?,?,?,?)",
            guild_id, user_id, moderator_id, reason, time.time())
        return row_id

    async def get_warnings(self, guild_id, user_id) -> list:
        return await self.all("SELECT * FROM warnings WHERE guild_id=? AND user_id=? "
                              "AND id NOT IN (SELECT warning_id FROM warning_revocations) ORDER BY id DESC",
                              guild_id, user_id)

    async def revoke_warning(self, guild_id, user_id, warning_id, moderator_id, reason):
        _, changed = await self.execute(
            "INSERT OR IGNORE INTO warning_revocations (warning_id, moderator_id, reason, created_at) "
            "SELECT id, ?, ?, ? FROM warnings WHERE guild_id=? AND user_id=? AND id=?",
            moderator_id, reason, time.time(), guild_id, user_id, warning_id)
        return bool(changed)

    # ── FAQ ──────────────────────────────────────────────────
    async def upsert_faq(self, question: str, normalized: str, answer: str, author: int,
                         *, review_id: int | None = None) -> bool:
        async with self.transaction() as db:
            if review_id is not None:
                claim = await db.execute(
                    "UPDATE qna_reviews SET status='answered' WHERE id=? AND status='pending'", (review_id,))
                if not claim.rowcount:
                    return False
            await db.execute(
                "INSERT INTO faq (question,normalized,answer,created_by,created_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(normalized) DO UPDATE SET question=excluded.question, answer=excluded.answer, "
                "created_by=excluded.created_by, created_at=excluded.created_at",
                (question, normalized, answer, author, time.time()))
            return True

    async def search_faq(self, text: str = "", limit: int = 25) -> list:
        return await self.all("SELECT * FROM faq WHERE instr(lower(question), lower(?)) > 0 OR ?='' "
                              "ORDER BY question LIMIT ?", text, text, limit)

    async def get_faq(self, faq_id: int):
        return await self.one("SELECT * FROM faq WHERE id=?", faq_id)

    async def find_faq(self, normalized: str):
        return await self.one("SELECT * FROM faq WHERE normalized=?", normalized)

    # ── Outlast ──────────────────────────────────────────────
    async def active_season(self, guild_id: int):
        return await self.one("SELECT * FROM outlast_seasons WHERE guild_id=? AND status='active'", guild_id)

    async def start_season(self, guild_id: int, name: str | None) -> tuple[int, str]:
        async with self.transaction() as db:
            async with db.execute("SELECT COALESCE(MAX(number),0)+1 FROM outlast_seasons WHERE guild_id=?",
                                  (guild_id,)) as cur:
                number = (await cur.fetchone())[0]
            name = name or f"Outlast Season {number}"
            await db.execute("INSERT INTO outlast_seasons (guild_id,number,name,created_at) VALUES (?,?,?,?)",
                             (guild_id, number, name, time.time()))
        return number, name

    async def contestants(self, season_id: int) -> list:
        return await self.all("SELECT * FROM outlast_contestants WHERE season_id=? ORDER BY joined_at", season_id)

    async def contestant(self, season_id: int, user_id: int):
        return await self.one("SELECT * FROM outlast_contestants WHERE season_id=? AND user_id=?",
                              season_id, user_id)

    async def reopen_application(self, guild_id, user_id, reviewer, reason):
        """Return a decision to pending without losing previous decisions or votes."""
        async with self.transaction() as db:
            app = await (await db.execute(
                "SELECT a.* FROM outlast_applications a JOIN outlast_seasons s ON s.id=a.season_id "
                "WHERE s.guild_id=? AND s.status='active' AND a.user_id=?", (guild_id, user_id))).fetchone()
            if not app or app["status"] not in ("accepted", "denied", "waitlist"):
                raise ValueError("No decided application for that person this season.")
            if app["status"] == "accepted":
                args = (app["season_id"], user_id)
                vote = await (await db.execute(
                    "SELECT 1 FROM outlast_episodes WHERE season_id=? AND ? IN (player_a,player_b) "
                    "AND status!='resolved'", args)).fetchone()
                if vote:
                    raise ValueError("Resolve this contestant’s current vote first.")
                removed = await db.execute(
                    "DELETE FROM outlast_contestants WHERE season_id=? AND user_id=? AND status='alive'", args)
                if not removed.rowcount:
                    raise ValueError("Cannot reopen an eliminated or missing contestant.")
            await db.execute("INSERT INTO outlast_history SELECT * FROM outlast_decisions WHERE application_id=?",
                             (app["id"],))
            await db.execute("DELETE FROM outlast_decisions WHERE application_id=?", (app["id"],))
            await db.execute("INSERT INTO outlast_history VALUES (?, 'reopened', ?, ?, ?)",
                             (app["id"], reviewer, reason, time.time()))
            await db.execute("UPDATE outlast_applications SET status='pending', reviewed_by=NULL WHERE id=?",
                             (app["id"],))
            return app

    async def review_application(self, app_id, reviewer, status, message):
        if status not in ("waitlist", "denied"):
            raise ValueError(status)
        async with self.transaction() as db:
            changed = await db.execute(
                "UPDATE outlast_applications SET status=?, reviewed_by=? WHERE id=? "
                "AND (status='pending' OR (status='waitlist' AND ?='denied')) "
                "AND season_id IN (SELECT id FROM outlast_seasons WHERE status='active')",
                (status, reviewer, app_id, status))
            if not changed.rowcount:
                return False
            await db.execute("INSERT INTO outlast_decisions VALUES (?,?,?,?,?)",
                             (app_id, status, reviewer, message, time.time()))
            return True

    async def accept_application(self, app_id: int, reviewer: int, capacity: int, message: str = ""):
        """Atomically accept. Returns (application_row, None) or (None, reason)."""
        async with self.transaction() as db:
            async with db.execute(
                    "SELECT a.*, s.status AS season_status FROM outlast_applications a "
                    "JOIN outlast_seasons s ON s.id=a.season_id WHERE a.id=?", (app_id,)) as cur:
                app = await cur.fetchone()
            if app is None or app["status"] not in ("pending", "waitlist"):
                return None, "That application was already decided."
            if app["season_status"] != "active":
                return None, "That season has ended."
            async with db.execute("SELECT COUNT(*) FROM outlast_contestants WHERE season_id=?",
                                  (app["season_id"],)) as cur:
                if (await cur.fetchone())[0] >= capacity:
                    return None, f"The roster is full ({capacity}). Use Waitlist instead."
            await db.execute("INSERT INTO outlast_contestants (season_id,user_id,ign,joined_at) VALUES (?,?,?,?)",
                             (app["season_id"], app["user_id"], app["ign"], time.time()))
            await db.execute("UPDATE outlast_applications SET status='accepted', reviewed_by=? WHERE id=?",
                             (reviewer, app_id))
            await db.execute("INSERT INTO outlast_decisions VALUES (?,?,?,?,?)",
                             (app_id, "accepted", reviewer, message, time.time()))
        return app, None

    async def cast_vote(self, episode_id: int, voter_id: int, contestant_id: int) -> str:
        """Returns 'ok', 'duplicate' or 'closed'."""
        async with self.transaction() as db:
            async with db.execute("SELECT * FROM outlast_episodes WHERE id=?", (episode_id,)) as cur:
                ep = await cur.fetchone()
            if (ep is None or ep["status"] != "open" or ep["ends_at"] <= time.time()
                    or contestant_id not in (ep["player_a"], ep["player_b"])):
                return "closed"
            cur = await db.execute("INSERT OR IGNORE INTO outlast_votes VALUES (?,?,?,?)",
                                   (episode_id, voter_id, contestant_id, time.time()))
            return "ok" if cur.rowcount else "duplicate"

    async def vote_counts(self, episode_id: int) -> dict[int, int]:
        rows = await self.all("SELECT contestant_id, COUNT(*) AS n FROM outlast_votes "
                              "WHERE episode_id=? GROUP BY contestant_id", episode_id)
        return {r["contestant_id"]: r["n"] for r in rows}

    async def latest_episode(self, season_id: int):
        return await self.one("SELECT * FROM outlast_episodes WHERE season_id=? ORDER BY number DESC LIMIT 1",
                              season_id)

    async def held_advantages(self, guild_id: int) -> list:
        return await self.all("SELECT * FROM outlast_advantages WHERE guild_id=? AND status='held'", guild_id)
