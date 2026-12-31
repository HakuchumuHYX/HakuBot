"""deer_pipe 插件数据库操作模块（沿用既有 userdata-v3.db 的 userdeer 表结构）"""

import asyncio
import sqlite3
from datetime import datetime
from uuid import uuid4

from nonebot import logger, require

require("nonebot_plugin_apscheduler")
from nonebot_plugin_apscheduler import scheduler

from plugins.deer_pipe.constants import DATABASE_PATH

_SCHEMA = """
CREATE TABLE IF NOT EXISTS userdeer (
    uuid CHAR(32) NOT NULL PRIMARY KEY,
    user_id VARCHAR NOT NULL,
    year INTEGER NOT NULL,
    month INTEGER NOT NULL,
    day INTEGER NOT NULL,
    count INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_userdeer_user_id ON userdeer (user_id);
"""

_initialized = False


def _connect() -> sqlite3.Connection:
    global _initialized
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH, timeout=5.0)
    if not _initialized:
        conn.executescript(_SCHEMA)
        _initialized = True
    return conn


def _query_deer_map(conn: sqlite3.Connection, user_id: str, now: datetime) -> dict[int, int]:
    rows = conn.execute(
        "SELECT day, count FROM userdeer WHERE user_id = ? AND year = ? AND month = ?",
        (user_id, now.year, now.month),
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def _cleanup_sync(now: datetime) -> int:
    with _connect() as conn:
        cursor = conn.execute(
            "DELETE FROM userdeer WHERE year != ? OR month != ?",
            (now.year, now.month),
        )
        return cursor.rowcount


@scheduler.scheduled_job(
    "cron",
    day=1,
    hour=4,
    id="deer_pipe_cleanup",
)
async def cleanup() -> None:
    """清理过期的签到数据（保留当前月份的数据）"""
    now = datetime.now()
    try:
        deleted = await asyncio.to_thread(_cleanup_sync, now)
        logger.info(f"deer_pipe 清理了 {deleted} 条过期签到记录")
    except Exception as e:
        logger.exception(f"deer_pipe 数据清理失败: {e}")


def _get_deer_map_sync(user_id: str, now: datetime) -> dict[int, int]:
    with _connect() as conn:
        return _query_deer_map(conn, user_id, now)


async def get_deer_map(user_id: str, now: datetime) -> dict[int, int]:
    """获取用户当月签到记录"""
    return await asyncio.to_thread(_get_deer_map_sync, user_id, now)


def _attend_sync(user_id: str, now: datetime) -> dict[int, int]:
    with _connect() as conn:
        deer_map = _query_deer_map(conn, user_id, now)
        if now.day in deer_map:
            deer_map[now.day] += 1
            conn.execute(
                "UPDATE userdeer SET count = ? WHERE user_id = ? AND year = ? AND month = ? AND day = ?",
                (deer_map[now.day], user_id, now.year, now.month, now.day),
            )
            logger.debug(f"用户 {user_id} 重复签到，当日次数: {deer_map[now.day]}")
        else:
            deer_map[now.day] = 1
            conn.execute(
                "INSERT INTO userdeer (uuid, user_id, year, month, day, count) VALUES (?, ?, ?, ?, ?, 1)",
                (uuid4().hex, user_id, now.year, now.month, now.day),
            )
            logger.debug(f"用户 {user_id} 首次签到")
        return deer_map


async def attend(user_id: str, now: datetime) -> dict[int, int]:
    """执行签到操作"""
    return await asyncio.to_thread(_attend_sync, user_id, now)


def _attend_past_sync(user_id: str, now: datetime, day: int) -> tuple[bool, dict[int, int]]:
    with _connect() as conn:
        deer_map = _query_deer_map(conn, user_id, now)
        if day in deer_map:
            logger.debug(f"用户 {user_id} 尝试补签已签到的日期: {day}")
            return False, deer_map
        deer_map[day] = 1
        conn.execute(
            "INSERT INTO userdeer (uuid, user_id, year, month, day, count) VALUES (?, ?, ?, ?, ?, 1)",
            (uuid4().hex, user_id, now.year, now.month, day),
        )
        logger.debug(f"用户 {user_id} 补签成功: {now.month}月{day}日")
        return True, deer_map


async def attend_past(
    user_id: str, now: datetime, day: int
) -> tuple[bool, dict[int, int]]:
    """执行补签操作"""
    return await asyncio.to_thread(_attend_past_sync, user_id, now, day)
