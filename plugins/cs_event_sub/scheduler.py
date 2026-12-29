"""一个周期扫描任务，按赛事的 next_check_at 控制实际抓取频率。"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import pytz
from nonebot import logger, require

require("nonebot_plugin_apscheduler")
from nonebot_plugin_apscheduler import scheduler

from plugins.cs_event_sub.config import plugin_config
from plugins.cs_event_sub.data_manager import data_manager
from plugins.cs_event_sub.handler import (
    UPCOMING_WINDOW_HOURS,
    event_handler,
    get_event_state,
)

DEFAULT_INTERVAL_MINUTES = 3
ADAPTIVE_INTERVAL_TABLE = [(60, 3), (6 * 60, 30), (24 * 60, 180)]
POST_LIVE_GRACE_MINUTES = 30


@dataclass
class _Schedule:
    next_check_at: datetime
    last_live_seen_at: datetime | None = None


class EventScheduler:
    def __init__(self):
        self._tz = pytz.timezone(plugin_config.timezone)
        self._end_grace_days = max(0, plugin_config.auto_unsub_delay_days)
        self._events: dict[str, _Schedule] = {}
        self._had_receivers = False
        self._round_lock = asyncio.Lock()

    def start(self) -> None:
        self.sync_events()
        self._had_receivers = data_manager.has_enabled_groups()
        scheduler.add_job(
            self.check_due_events,
            "interval",
            minutes=1,
            id="cs_event_sub_check_due",
            replace_existing=True,
            # 第二拍要能进来，由 check_due_events 自己判断跳过，否则 apscheduler 每次记 WARNING
            max_instances=2,
            coalesce=True,
        )
        scheduler.add_job(
            self.daily_maintenance,
            "cron",
            hour=4,
            minute=30,
            id="cs_event_sub_daily_maintenance",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            self.auto_subscribe_big_events,
            "interval",
            days=plugin_config.auto_sub_interval_days,
            id="cs_event_sub_auto_subscribe",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        logger.info("[CS_SUB] 周期检查、每日维护和自动订阅任务已启动")

    def sync_events(self, *, wake: bool = False) -> None:
        subscribed = data_manager.get_all_subscribed_event_ids()
        now = datetime.now(self._tz)
        for event_id in self._events.keys() - subscribed:
            self._events.pop(event_id)
        for event_id in subscribed:
            if event_id not in self._events:
                self._events[event_id] = _Schedule(now)
            elif wake:
                self._events[event_id].next_check_at = now
        event_handler.cleanup_unsubscribed()

    async def check_due_events(self) -> None:
        # 所有页面排队走同一个 FlareSolverr，大赛期间一轮常超过 1 分钟；
        # 跳过这一拍不会漏检，没轮到的赛事下一拍按 next_check_at 照样查。
        if self._round_lock.locked():
            logger.debug("[CS_SUB] 上一轮检查还没结束，跳过本拍")
            return
        async with self._round_lock:
            await self._check_due_events()

    async def _check_due_events(self) -> None:
        if not data_manager.has_enabled_groups():
            self._had_receivers = False
            return
        if not self._had_receivers:
            # 从全部关闭恢复时补一轮自动订阅，不必等七天心跳。
            self._had_receivers = True
            await self.auto_subscribe_big_events()
        self.sync_events()
        for event_id in sorted(self._events):
            schedule = self._events.get(event_id)
            if schedule is not None and schedule.next_check_at <= datetime.now(
                self._tz
            ):
                await self._check_event(event_id)

    async def _check_event(self, event_id: str) -> None:
        sub = data_manager.get_subscription(event_id)
        if sub is None:
            return
        now = datetime.now(self._tz)
        schedule = self._events.setdefault(event_id, _Schedule(now))
        state = get_event_state(sub, now, self._end_grace_days)
        if state == "NOT_ONGOING":
            start_at = self._tz.localize(
                datetime.combine(
                    date.fromisoformat(sub.start_date),
                    time.min,
                )
            )
            schedule.next_check_at = start_at - timedelta(hours=UPCOMING_WINDOW_HOURS)
            return
        if state not in ("ONGOING", "UPCOMING"):
            schedule.next_check_at = now + timedelta(days=1)
            if state == "UNKNOWN":
                logger.warning(f"[CS_SUB] 赛事 {event_id} 日期无效，等待维护补全")
            return

        result = await event_handler.run_check_for_event(sub)
        sub = data_manager.get_subscription(event_id)
        if sub is None:
            self.sync_events()
            return

        now = datetime.now(self._tz)
        if result.live_seen_at is not None:
            schedule.last_live_seen_at = result.live_seen_at
        in_grace = (
            schedule.last_live_seen_at is not None
            and now - schedule.last_live_seen_at
            <= timedelta(minutes=POST_LIVE_GRACE_MINUTES)
        )
        watching_mvp = sub.mvp_status == "watching"
        # 本轮看到直播时 last_live_seen_at 刚更新，也落在宽限期里
        if result.has_error or in_grace or watching_mvp:
            minutes = DEFAULT_INTERVAL_MINUTES
        elif result.next_minutes_hint is None:
            minutes = 360
        else:
            minutes = next(
                (
                    interval
                    for upper, interval in ADAPTIVE_INTERVAL_TABLE
                    if result.next_minutes_hint <= upper
                ),
                360,
            )
        jitter = random.randint(0, max(0, plugin_config.scheduler_jitter_seconds))
        schedule.next_check_at = now + timedelta(minutes=minutes, seconds=jitter)
        if result.retry_at:
            schedule.next_check_at = max(
                schedule.next_check_at,
                datetime.fromtimestamp(result.retry_at, self._tz),
            )
        logger.debug(
            f"[CS_SUB] 赛事 {event_id} 下次检查：{schedule.next_check_at.isoformat()}"
        )

    async def daily_maintenance(self) -> None:
        # 和周期检查共用轮次锁：维护要等这一轮跑完，维护期间的检查拍直接跳过
        async with self._round_lock:
            try:
                await event_handler.daily_maintenance()
            finally:
                self.sync_events(wake=True)

    async def auto_subscribe_big_events(self) -> list[str]:
        try:
            return await event_handler.auto_subscribe_big_events()
        finally:
            self.sync_events()


event_scheduler = EventScheduler()
