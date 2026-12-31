"""SQLite：群内积分和每日次数"""

import asyncio
import sqlite3
from datetime import date

from plugins.pjsk_guess_song.config import DB_FILE

# daily.kind 为 play 或 listen；scope 在独立限额时为群号，否则为空串
_SCHEMA = """
CREATE TABLE IF NOT EXISTS scores (
    group_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    user_name TEXT NOT NULL,
    score INTEGER NOT NULL,
    PRIMARY KEY (group_id, user_id)
);
CREATE TABLE IF NOT EXISTS daily (
    user_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    kind TEXT NOT NULL,
    date TEXT NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (user_id, scope, kind)
);
"""


def _init() -> None:
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_FILE) as db:
        db.executescript(_SCHEMA)


async def init() -> None:
    await asyncio.to_thread(_init)


def _add_score(group_id: str, user_id: str, user_name: str) -> None:
    with sqlite3.connect(DB_FILE) as db:
        db.execute(
            """
            INSERT INTO scores (group_id, user_id, user_name, score) VALUES (?, ?, ?, 1)
            ON CONFLICT (group_id, user_id) DO UPDATE SET
                score = score + 1, user_name = excluded.user_name
            """,
            (group_id, user_id, user_name),
        )


async def add_score(group_id: str, user_id: str, user_name: str) -> None:
    await asyncio.to_thread(_add_score, group_id, user_id, user_name)


def _leaderboard(group_id: str, limit: int) -> list[tuple[str, int]]:
    with sqlite3.connect(DB_FILE) as db:
        rows = db.execute(
            "SELECT user_name, score FROM scores WHERE group_id = ? ORDER BY score DESC LIMIT ?",
            (group_id, limit),
        ).fetchall()
    return [tuple(row) for row in rows]


async def leaderboard(group_id: str, limit: int) -> list[tuple[str, int]]:
    return await asyncio.to_thread(_leaderboard, group_id, limit)


def _daily_count(user_id: str, scope: str, kind: str) -> int:
    with sqlite3.connect(DB_FILE) as db:
        row = db.execute(
            "SELECT count FROM daily WHERE user_id = ? AND scope = ? AND kind = ? AND date = ?",
            (user_id, scope, kind, date.today().isoformat()),
        ).fetchone()
    return row[0] if row else 0


async def daily_count(user_id: str, scope: str, kind: str) -> int:
    return await asyncio.to_thread(_daily_count, user_id, scope, kind)


def _bump_daily(user_id: str, scope: str, kind: str) -> None:
    with sqlite3.connect(DB_FILE) as db:
        db.execute(
            """
            INSERT INTO daily (user_id, scope, kind, date, count) VALUES (?, ?, ?, ?, 1)
            ON CONFLICT (user_id, scope, kind) DO UPDATE SET
                count = CASE WHEN date = excluded.date THEN count + 1 ELSE 1 END,
                date = excluded.date
            """,
            (user_id, scope, kind, date.today().isoformat()),
        )


async def bump_daily(user_id: str, scope: str, kind: str) -> None:
    await asyncio.to_thread(_bump_daily, user_id, scope, kind)
