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
from plugins.cs_event_sub.data_manager import EventSubscription, data_manager
from plugins.cs_event_sub.handler import (
    UPCOMING_WINDOW_HOURS,
    event_handler,
    get_event_state,
)
from plugins.cs_event_sub.models import EventCheckResult
from plugins.cs_event_sub.providers import provider_client

ACTIVE_INTERVAL_MINUTES = 3
NEAR_IDLE_WINDOW_MINUTES = 120
NEAR_IDLE_INTERVAL_MINUTES = 30
IDLE_INTERVAL_MINUTES = 180
PRE_MATCH_WAKE_MINUTES = 10
MVP_INITIAL_WAIT_MINUTES = 15
MVP_POLL_INTERVAL_MINUTES = 10
ERROR_BACKOFF_MINUTES = (5, 15, 30, 60)


@dataclass
class _Schedule:
    next_check_at: datetime
    consecutive_errors: int = 0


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

    def _to_aware(self, iso_ts: str) -> datetime:
        dt = datetime.fromisoformat(iso_ts)
        return dt.astimezone(self._tz) if dt.tzinfo is not None else self._tz.localize(dt)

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
        schedule.next_check_at = self._compute_next_check_at(sub, result, schedule, now)
        logger.debug(
            f"[CS_SUB] 赛事 {event_id} 下次检查：{schedule.next_check_at.isoformat()}"
        )

    def _compute_next_check_at(
        self,
        sub: EventSubscription,
        result: EventCheckResult,
        schedule: _Schedule,
        now: datetime,
    ) -> datetime:
        jitter = timedelta(
            seconds=random.randint(0, max(0, plugin_config.scheduler_jitter_seconds))
        )
        if result.has_error:
            schedule.consecutive_errors += 1
            idx = min(schedule.consecutive_errors - 1, len(ERROR_BACKOFF_MINUTES) - 1)
            next_at = now + timedelta(minutes=ERROR_BACKOFF_MINUTES[idx]) + jitter
            if result.retry_at:
                next_at = max(
                    next_at, datetime.fromtimestamp(result.retry_at, self._tz)
                )
            return next_at

        schedule.consecutive_errors = 0

        if sub.mvp_status == "watching" and provider_client.supports_event_mvp:
            watch_since = self._to_aware(sub.mvp_watch_since)
            first_check = watch_since + timedelta(minutes=MVP_INITIAL_WAIT_MINUTES)
            base = (
                first_check
                if now < first_check
                else now + timedelta(minutes=MVP_POLL_INTERVAL_MINUTES)
            )
            return base + jitter

        if result.is_active:
            return now + timedelta(minutes=ACTIVE_INTERVAL_MINUTES) + jitter

        if result.next_match_at is None:
            return now + timedelta(minutes=IDLE_INTERVAL_MINUTES) + jitter

        wake_before_match = result.next_match_at - timedelta(
            minutes=PRE_MATCH_WAKE_MINUTES
        )
        near_boundary = result.next_match_at - timedelta(
            minutes=NEAR_IDLE_WINDOW_MINUTES
        )
        if now >= near_boundary:
            target = min(
                now + timedelta(minutes=NEAR_IDLE_INTERVAL_MINUTES),
                wake_before_match,
            )
        else:
            target = min(
                now + timedelta(minutes=IDLE_INTERVAL_MINUTES),
                near_boundary,
            )
        return max(now + timedelta(minutes=1), target) + jitter

    async def daily_maintenance(self) -> None:
        # 和周期检查共用轮次锁：维护要等这一轮跑完，维护期间的检查拍直接跳过
        refreshed_event_ids: list[str] = []
        async with self._round_lock:
            try:
                refreshed_event_ids = await event_handler.daily_maintenance()
            finally:
                self.sync_events()
                now = datetime.now(self._tz)
                for event_id in refreshed_event_ids:
                    if event_id in self._events:
                        self._events[event_id].next_check_at = now

    async def auto_subscribe_big_events_if_due(self) -> list[str]:
        """启动时按持久化的 last_auto_sub_at 判断是否到期，避免每日重启重复刷列表。"""
        last = data_manager.get_last_auto_sub_at()
        if last:
            try:
                elapsed = datetime.now() - datetime.fromisoformat(last)
                if elapsed < timedelta(days=plugin_config.auto_sub_interval_days):
                    logger.debug(
                        f"[CS_SUB] 距上次自动订阅未满 {plugin_config.auto_sub_interval_days} 天"
                        f"（上次：{last}），跳过启动自动订阅"
                    )
                    return []
            except ValueError:
                logger.warning(f"[CS_SUB] last_auto_sub_at 格式无效 ({last})，重新执行自动订阅")
        return await self.auto_subscribe_big_events()

    async def auto_subscribe_big_events(self) -> list[str]:
        try:
            return await event_handler.auto_subscribe_big_events()
        finally:
            self.sync_events()


event_scheduler = EventScheduler()
