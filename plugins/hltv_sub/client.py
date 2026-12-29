"""HLTV 页面数据获取、缓存与访问冷却。"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import pytz
from bs4 import BeautifulSoup
from nonebot import logger

from utils.json_io import atomic_write_json, load_json
from utils.network.flaresolverr import (
    FlareSolverrError,
    FlareSolverrSolution,
    flaresolverr,
)
from utils.paths import PluginPaths

from plugins.hltv_sub.config import plugin_config
from plugins.hltv_sub.models import EventInfo, EventMatchesPage, MatchStats, ResultInfo
from plugins.hltv_sub.parsers.events import parse_big_events, parse_event_info
from plugins.hltv_sub.parsers.matches import parse_event_matches_page
from plugins.hltv_sub.parsers.results import parse_event_results
from plugins.hltv_sub.parsers.stats import parse_match_stats


class HLTVFetchError(Exception):
    def __init__(self, reason: str, *, retry_at: float = 0):
        self.reason = reason
        self.retry_at = retry_at
        message = f"HLTV 暂时无法访问（{reason}）"
        if retry_at:
            when = datetime.fromtimestamp(retry_at, timezone.utc).astimezone(
                timezone(timedelta(hours=8))
            )
            message = f"HLTV 已暂停访问（{reason}），下次允许尝试：{when:%m-%d %H:%M:%S}（北京时间）"
        super().__init__(message)


@dataclass
class FetchResult:
    text: str
    final_url: str = ""


class HLTVClient:
    BASE_URL = "https://www.hltv.org"

    def __init__(self) -> None:
        self._tz = pytz.timezone(plugin_config.timezone)
        self._timeout = plugin_config.flaresolverr_timeout_seconds
        self._interval = plugin_config.request_interval_seconds
        self._cooldown = plugin_config.block_cooldown_seconds
        self._max_cooldown = plugin_config.block_cooldown_max_seconds
        self._state_path = PluginPaths("hltv_sub").data / "http_state.json"
        self._lock = asyncio.Lock()
        self._last_request = 0.0
        self._request_count = 0
        # 记抓取时刻而非过期时刻：同一页面，后台检查要新鲜的，群命令可以接受旧一点的。
        self._cache: OrderedDict[str, tuple[float, FetchResult]] = OrderedDict()
        self._inflight: dict[str, asyncio.Task] = {}
        self._probe: asyncio.Task | None = None
        self._closed = False
        state = load_json(self._state_path, missing_ok=True, default={})
        if not state.success:
            raise ValueError("HLTV 暂停状态文件无法读取")
        self._blocked_until = state.data.get("blocked_until", 0.0)
        self._blocks = state.data.get("blocks", 0)

    async def get_big_events(self) -> list[EventInfo]:
        """获取 Big Events（正在进行 + 即将举行的赛事）"""
        page = await self._fetch(
            f"{self.BASE_URL}/events", cache_key="events", ttl=3600
        )
        return parse_big_events(page.text, self._tz)

    async def get_event_info(
        self,
        event_id: str,
        event_title: str = "",
        *,
        max_age: int = 3600,
    ) -> EventInfo:
        """获取赛事详细信息"""
        title_slug = event_title.lower().replace(" ", "-") if event_title else "event"
        url = f"{self.BASE_URL}/events/{event_id}/{title_slug}"

        page = await self._fetch(url, cache_key=f"event:{event_id}", ttl=max_age)

        return parse_event_info(page.text, event_id=event_id, tz=self._tz)

    async def get_event_results(
        self,
        event_id: str,
        max_results: int = 20,
        *,
        force_refresh: bool = False,
        max_age: int = 120,
    ) -> list[ResultInfo]:
        """获取赛事的已结束比赛结果"""
        url = f"{self.BASE_URL}/results?event={event_id}"
        page = await self._fetch(
            url,
            cache_key=f"results:{event_id}",
            ttl=max_age,
            force_refresh=force_refresh,
        )

        results = parse_event_results(page.text, self._tz, max_results=max_results)
        logger.debug(
            f"[HLTV][RESULTS] parsed event={event_id} count={len(results)} max_results={max_results}"
        )
        return results

    async def get_match_stats(
        self, match_id: str, team1: str = "", team2: str = "", event_title: str = ""
    ) -> MatchStats:
        """获取比赛详细数据"""
        # slug 只用于 URL 友好，不影响 match_id 定位。
        t1_slug = team1.lower().replace(" ", "-") if team1 else "team1"
        t2_slug = team2.lower().replace(" ", "-") if team2 else "team2"
        event_slug = event_title.lower().replace(" ", "-") if event_title else "event"

        url = f"{self.BASE_URL}/matches/{match_id}/{t1_slug}-vs-{t2_slug}-{event_slug}"
        logger.debug(f"[HLTV][STATS] fetch_start match_id={match_id} url={url}")

        page = await self._fetch(url, cache_key=f"stats:{match_id}", ttl=60)

        parsed = parse_match_stats(
            page.text,
            match_id=match_id,
            tz=self._tz,
            team1=team1,
            team2=team2,
            event_title=event_title,
        )

        logger.debug(
            f"[HLTV][STATS] parse_ok match_id={match_id} maps={len(parsed.maps)} players={len(parsed.players)}"
        )
        return parsed

    async def get_latest_result_with_stats(
        self, event_id: str, event_title: str = ""
    ) -> MatchStats | None:
        """获取最近一场比赛的详细数据"""
        results = await self.get_event_results(event_id, max_results=1)
        if not results:
            logger.warning(f"[HLTV][LATEST_STATS] no_results event={event_id}")
            return None

        result = results[0]
        logger.debug(
            f"[HLTV][LATEST_STATS] picked_latest event={event_id} match_id={result.id} "
            f"teams={result.team1} vs {result.team2}"
        )

        return await self.get_match_stats(
            result.id,
            team1=result.team1,
            team2=result.team2,
            event_title=event_title,
        )

    async def get_event_matches(
        self,
        event_id: str,
        *,
        include_partial_tbd: bool = False,
        max_age: int = 120,
    ) -> EventMatchesPage:
        page = await self._fetch(
            f"{self.BASE_URL}/events/{event_id}/matches",
            cache_key=f"matches:{event_id}",
            ttl=max_age,
        )
        return parse_event_matches_page(
            page.text,
            page.final_url,
            event_id,
            self._tz,
            include_partial_tbd=include_partial_tbd,
        )

    def _save_state(self) -> None:
        atomic_write_json(
            self._state_path,
            {"blocked_until": self._blocked_until, "blocks": self._blocks},
        )

    def _check_pause(self) -> None:
        if time.time() < self._blocked_until:
            raise HLTVFetchError("访问冷却中", retry_at=self._blocked_until)
        if self._probe is not None and self._probe is not asyncio.current_task():
            raise HLTVFetchError("恢复探测中")

    def _pause(self, reason: str) -> HLTVFetchError:
        self._blocks += 1
        delay = min(self._cooldown * 2 ** min(self._blocks - 1, 20), self._max_cooldown)
        self._blocked_until = time.time() + delay
        self._save_state()
        logger.warning(f"[HLTV] 暂停访问 reason={reason} seconds={delay}")
        return HLTVFetchError(reason, retry_at=self._blocked_until)

    async def close(self) -> None:
        self._closed = True
        tasks = list(self._inflight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._cache.clear()

    async def _fetch(
        self,
        url: str,
        *,
        cache_key: str,
        ttl: int,
        force_refresh: bool = False,
    ) -> FetchResult:
        if self._closed:
            raise HLTVFetchError("客户端已关闭")
        cached = self._cache.get(cache_key)
        if not force_refresh and cached and time.monotonic() - cached[0] < ttl:
            self._cache.move_to_end(cache_key)
            logger.debug(f"[HLTV] cache_hit page={cache_key}")
            return cached[1]
        task = self._inflight.get(cache_key)
        if task is not None:
            return await asyncio.shield(task)
        self._check_pause()
        task = asyncio.create_task(self._fetch_and_cache(url, cache_key))
        self._inflight[cache_key] = task
        # 到期后的第一个调用占用探测权，避免同时排入其他页面。
        if self._blocked_until:
            self._probe = task
        task.add_done_callback(lambda done: self._finish(cache_key, done))
        return await asyncio.shield(task)

    def _finish(self, key: str, task: asyncio.Task) -> None:
        self._inflight.pop(key, None)
        if self._probe is task:
            self._probe = None
        if not task.cancelled():
            task.exception()

    async def _fetch_and_cache(self, url: str, key: str) -> FetchResult:
        async with self._lock:
            self._check_pause()
            try:
                result = await self._request(url, key)
            except HLTVFetchError as exc:
                raise self._pause(exc.reason) from None
            if self._blocked_until:
                self._blocks = 0
                self._blocked_until = 0
                self._save_state()
                logger.info("[HLTV] 恢复访问")
            self._cache[key] = (time.monotonic(), result)
            self._cache.move_to_end(key)
            while len(self._cache) > 256:
                self._cache.popitem(last=False)
            return result

    @staticmethod
    def _validate_page(solution: FlareSolverrSolution) -> None:
        html = solution.html
        if not html.strip():
            raise FlareSolverrError("页面响应为空", recoverable=True)
        try:
            parts = urlsplit(solution.url)
        except ValueError:
            raise FlareSolverrError("页面地址无效", recoverable=True) from None
        if parts.scheme != "https" or parts.hostname != "www.hltv.org":
            raise FlareSolverrError("页面跳转到了非 HLTV 地址", recoverable=True)

        # FlareSolverr 的 solution.status 固定为 200，必须检查实际页面。
        soup = BeautifulSoup(html, "lxml")
        title = soup.title.get_text(" ", strip=True).lower() if soup.title else ""
        heading = soup.h1.get_text(" ", strip=True).lower() if soup.h1 else ""
        blocked = (
            any(
                marker in title or marker in heading
                for marker in (
                    "just a moment",
                    "access denied",
                    "sorry, you have been blocked",
                )
            )
            or soup.select_one(
                "#challenge-form, #cf-challenge-running, #cf-please-wait, "
                "#challenge-spinner, #turnstile-wrapper, .cf-error-details"
            )
            is not None
        )
        if blocked:
            raise FlareSolverrError("页面仍为挑战或拒绝访问页", recoverable=True)
        if "hltv.org" not in title or any(
            marker in title for marker in ("not found", "server error", "unavailable")
        ):
            raise FlareSolverrError("无法识别 HLTV 页面", recoverable=True)
        body = soup.body
        if body is not None:
            # Cookie 弹窗不能作为赛程正文存在的证据。
            for element in body.select(
                "script, style, template, noscript, #onetrust-consent-sdk"
            ):
                element.decompose()
        if body is None or not body.get_text(" ", strip=True):
            raise FlareSolverrError("页面正文为空", recoverable=True)

    async def _request(self, url: str, key: str) -> FetchResult:
        delay = self._last_request + self._interval - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        self._check_pause()
        self._last_request = time.monotonic()
        self._request_count += 1
        logger.debug(f"[HLTV] request page={key} count={self._request_count}")
        try:
            solution = await flaresolverr.get(
                url,
                timeout_seconds=self._timeout,
                validate=self._validate_page,
            )
        except FlareSolverrError as exc:
            raise HLTVFetchError(exc.reason) from None
        logger.debug(
            f"[HLTV] response page={key} "
            f"elapsed={time.monotonic() - self._last_request:.2f}s"
        )
        return FetchResult(text=solution.html, final_url=solution.url)


hltv_client = HLTVClient()
