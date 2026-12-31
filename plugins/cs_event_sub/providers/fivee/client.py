"""5EPlay 赛事数据 HTTP 客户端（直连 JSON 接口 + 内存缓存 + 并发去重）。"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from nonebot import logger

from plugins.cs_event_sub.config import plugin_config
from plugins.cs_event_sub.models import (
    EventInfo,
    EventMatchesPage,
    FetchError,
    MatchStats,
    ResultInfo,
)
from plugins.cs_event_sub.providers.common import TTLCache
from plugins.cs_event_sub.providers.fivee.parser import (
    parse_big_events,
    parse_event_info,
    parse_event_matches,
    parse_event_results,
    parse_match_stats,
)

APP_BASE_URL = "https://app.5eplay.com"
CDN_BASE_URL = "https://esports-data.5eplaycdn.com"
REQUEST_TIMEOUT_SECONDS = 15.0
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://event.5eplay.com/",
}
BIG_EVENT_LOOKBACK_DAYS = 30
BIG_EVENT_LOOKAHEAD_DAYS = 60


def _to_5e_id(raw_id: str, prefix: str) -> str:
    raw_id = raw_id.strip()
    return f"{prefix}{raw_id}" if raw_id.isdigit() else raw_id


class FiveEPlayClient:
    supports_event_mvp = False

    def __init__(self) -> None:
        self._tz = ZoneInfo(plugin_config.timezone)
        self._interval = plugin_config.request_interval_seconds
        self._http: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()
        self._last_request = 0.0
        self._cache: TTLCache[Any] = TTLCache()
        self._inflight: dict[str, asyncio.Task] = {}
        self._closed = False

    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            # 5EPlay 为国内接口，强制直连避免受宿主机代理影响。
            self._http = httpx.AsyncClient(
                headers=HEADERS,
                timeout=REQUEST_TIMEOUT_SECONDS,
                trust_env=False,
            )
        return self._http

    async def close(self) -> None:
        self._closed = True
        tasks = list(self._inflight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._cache.clear()
        if self._http is not None and not self._http.is_closed:
            await self._http.aclose()
            self._http = None

    async def _fetch_json(
        self,
        method: str,
        url: str,
        *,
        cache_key: str,
        ttl: int,
        force_refresh: bool = False,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        if self._closed:
            raise FetchError("客户端已关闭", source="5EPlay")
        if not force_refresh and (cached := self._cache.get(cache_key, ttl)) is not None:
            logger.debug(f"[5EPlay] cache_hit key={cache_key}")
            return cached
        task = self._inflight.get(cache_key)
        if task is not None:
            return await asyncio.shield(task)

        task = asyncio.create_task(
            self._request_and_cache(
                method,
                url,
                cache_key,
                params=params,
                json_body=json_body,
            )
        )
        self._inflight[cache_key] = task
        task.add_done_callback(lambda done: self._finish(cache_key, done))
        return await asyncio.shield(task)

    def _finish(self, key: str, task: asyncio.Task) -> None:
        self._inflight.pop(key, None)
        if not task.cancelled():
            task.exception()

    async def _request_and_cache(
        self,
        method: str,
        url: str,
        key: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        async with self._lock:
            delay = self._last_request + self._interval - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._last_request = time.monotonic()
            logger.debug(f"[5EPlay] request key={key} {method} {url}")
            try:
                resp = await self._client().request(
                    method, url, params=params, json=json_body
                )
            except httpx.TimeoutException:
                logger.warning(f"[5EPlay] 请求超时 key={key}")
                raise FetchError("请求超时", source="5EPlay") from None
            except httpx.HTTPError as exc:
                logger.warning(f"[5EPlay] 网络异常 key={key}: {exc}")
                raise FetchError("网络请求失败", source="5EPlay") from None

            if resp.status_code != 200:
                logger.warning(
                    f"[5EPlay] 非 200 响应 key={key} status={resp.status_code}"
                )
                raise FetchError(
                    f"接口返回 HTTP {resp.status_code}", source="5EPlay"
                )
            try:
                payload = resp.json()
            except ValueError:
                logger.warning(f"[5EPlay] JSON 解析失败 key={key}")
                raise FetchError("响应格式异常", source="5EPlay") from None

            if not isinstance(payload, dict) or payload.get("errcode") != 0:
                msg = (
                    payload.get("message")
                    if isinstance(payload, dict)
                    else "接口返回异常"
                )
                logger.warning(
                    f"[5EPlay] 接口业务错误 key={key} "
                    f"errcode={payload.get('errcode') if isinstance(payload, dict) else None} "
                    f"msg={msg}"
                )
                raise FetchError(str(msg or "接口返回错误"), source="5EPlay")

            data = payload.get("data")
            self._cache.set(key, data)
            return data

    async def _fetch_sessions(
        self,
        event_id: str,
        *,
        max_age: int = 120,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        tt_id = _to_5e_id(event_id, "csgo_tt_")
        data = await self._fetch_json(
            "GET",
            f"{APP_BASE_URL}/api/tournament/event_session_list",
            cache_key=f"sessions:{event_id}",
            ttl=max_age,
            force_refresh=force_refresh,
            params={"tt_id": tt_id, "game_type": 1},
        )
        return (data or {}).get("matches") or []

    async def get_big_events(self) -> list[EventInfo]:
        """获取 Big Events（正在进行 + 未来 60 天内的一线大赛）。"""
        today = datetime.now(self._tz).date()
        start_bound = today - timedelta(days=BIG_EVENT_LOOKBACK_DAYS)
        end_bound = today + timedelta(days=BIG_EVENT_LOOKAHEAD_DAYS)
        body = {
            "tournaments_options": {
                "cursor": "",
                "player_id": "",
                "team_id": "",
                "time_type": "self",
                "time_value": (
                    f"{start_bound.isoformat()} 00:00:00_"
                    f"{end_bound.isoformat()} 23:59:59"
                ),
                "grade": ["1", "7", "2", "3"],
                "tt_series": [],
                "tt_bonus": [],
                "page_token": "",
            }
        }
        data = await self._fetch_json(
            "POST",
            f"{APP_BASE_URL}/api/csgo/tournament/csgo_event_list_v1",
            cache_key="events",
            ttl=3600,
            json_body=body,
        )
        return parse_big_events(data)

    async def get_event_info(
        self,
        event_id: str,
        event_title: str = "",
        *,
        max_age: int = 3600,
    ) -> EventInfo:
        """获取赛事详细信息。"""
        tt_id = _to_5e_id(event_id, "csgo_tt_")
        data = await self._fetch_json(
            "GET",
            f"{CDN_BASE_URL}/v1/api/csgo/tournaments/{tt_id}/introduction",
            cache_key=f"event:{event_id}",
            ttl=max_age,
        )
        return parse_event_info(data, event_id, self._tz, event_title=event_title)

    async def get_event_matches(
        self,
        event_id: str,
        *,
        include_partial_tbd: bool = False,
        max_age: int = 120,
    ) -> EventMatchesPage:
        """获取赛事直播中与未开始的比赛及时间提示。"""
        raw_matches = await self._fetch_sessions(event_id, max_age=max_age)
        return parse_event_matches(
            raw_matches,
            event_id,
            self._tz,
            include_partial_tbd=include_partial_tbd,
        )

    async def get_event_results(
        self,
        event_id: str,
        max_results: int = 20,
        *,
        force_refresh: bool = False,
        max_age: int = 120,
    ) -> list[ResultInfo]:
        """获取赛事的已结束比赛结果（复用 event_session_list 缓存）。"""
        raw_matches = await self._fetch_sessions(
            event_id, max_age=max_age, force_refresh=force_refresh
        )
        return parse_event_results(
            raw_matches,
            event_id,
            self._tz,
            max_results=max_results,
        )

    async def get_match_stats(
        self, match_id: str, team1: str = "", team2: str = "", event_title: str = ""
    ) -> MatchStats:
        """获取单场比赛详细数据（总数据 + 单图数据 + BP）。"""
        mc_id = _to_5e_id(match_id, "csgo_mc_")
        data = await self._fetch_json(
            "GET",
            f"{CDN_BASE_URL}/v1/api/csgo/matches/{mc_id}/data",
            cache_key=f"stats:{match_id}",
            ttl=60,
        )
        return parse_match_stats(
            data,
            match_id,
            self._tz,
            team1=team1,
            team2=team2,
            event_title=event_title,
        )

    async def get_latest_result_with_stats(
        self, event_id: str, event_title: str = ""
    ) -> MatchStats | None:
        """获取最近一场已结束比赛的详细数据。"""
        results = await self.get_event_results(event_id, max_results=1)
        if not results:
            logger.warning(f"[5EPlay][LATEST_STATS] no_results event={event_id}")
            return None

        result = results[0]
        return await self.get_match_stats(
            result.id,
            team1=result.team1,
            team2=result.team2,
            event_title=event_title,
        )
