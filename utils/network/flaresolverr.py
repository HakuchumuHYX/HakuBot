"""Bot 级共享 FlareSolverr 单会话客户端。

全 Bot 共用同一个浏览器会话并串行访问，避免多插件同时拉起多个 Chromium；
空闲超时后自动销毁远端会话释放内存，Bot 关闭时由 core.bootstrap 统一清理。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from uuid import uuid4

import httpx
from nonebot import logger
from pydantic import Field

from core.settings import ConfigModel, load_config
from utils.json_io import atomic_write_json, load_json
from utils.paths import project_root

_RECONNECT_DELAY_SECONDS = 8
_CONTROL_TIMEOUT_SECONDS = 15
_CREATE_TIMEOUT_SECONDS = 60
_CLOSE_DESTROY_TIMEOUT_SECONDS = 5


class _Config(ConfigModel):
    # 空字符串表示未启用 FlareSolverr。
    url: str
    idle_seconds: int = Field(gt=0)


class _ConnectionDropped(Exception):
    """连接层中断（例如容器刚 OOM 重启），允许短延迟重连一次。"""


class FlareSolverrError(Exception):
    def __init__(self, reason: str, *, recoverable: bool = False):
        self.reason = reason
        self.recoverable = recoverable
        super().__init__(reason)


@dataclass
class FlareSolverrSolution:
    html: str
    url: str
    status: int


PageValidator = Callable[[FlareSolverrSolution], None]


class _BatchSession:
    def __init__(self, owner: FlareSolverrClient) -> None:
        self._owner = owner

    async def get(
        self,
        url: str,
        *,
        timeout_seconds: int = 60,
        validate: PageValidator | None = None,
    ) -> FlareSolverrSolution:
        return await self._owner._request_locked(
            "request.get",
            url=url,
            timeout_seconds=timeout_seconds,
            post_data=None,
            validate=validate,
        )

    async def post(
        self,
        url: str,
        *,
        post_data: str,
        timeout_seconds: int = 60,
        validate: PageValidator | None = None,
    ) -> FlareSolverrSolution:
        return await self._owner._request_locked(
            "request.post",
            url=url,
            timeout_seconds=timeout_seconds,
            post_data=post_data,
            validate=validate,
        )


class FlareSolverrClient:
    def __init__(self, config: _Config) -> None:
        self._endpoint = config.url.strip()
        self._idle_seconds = config.idle_seconds
        self._state_path = project_root() / "data/shared/flaresolverr_session.json"
        self._client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()
        self._idle_task: asyncio.Task | None = None
        self._closed = False
        state = load_json(self._state_path, missing_ok=True, default={})
        if not state.success:
            raise ValueError("FlareSolverr 会话状态文件无法读取")
        session_id = state.data.get("session_id", "")
        self._session_id = session_id if isinstance(session_id, str) else ""

    @property
    def enabled(self) -> bool:
        return bool(self._endpoint)

    def _save_state(self) -> None:
        atomic_write_json(self._state_path, {"session_id": self._session_id})

    def _cancel_idle(self) -> None:
        if self._idle_task is not None:
            self._idle_task.cancel()
            self._idle_task = None

    def _schedule_idle(self) -> None:
        self._cancel_idle()
        self._idle_task = asyncio.create_task(self._close_idle())

    async def _close_idle(self) -> None:
        with suppress(asyncio.CancelledError):
            await asyncio.sleep(self._idle_seconds)
            async with self._lock:
                self._idle_task = None
                if not self._closed and self._session_id:
                    await self._destroy_session("空闲超时")

    @asynccontextmanager
    async def batch(self) -> AsyncIterator[_BatchSession]:
        """在单次持锁期间连续发多步请求，复用同一个远端会话。"""
        async with self._lock:
            self._cancel_idle()
            try:
                yield _BatchSession(self)
            finally:
                if not self._closed and self._session_id:
                    self._schedule_idle()

    async def get(
        self,
        url: str,
        *,
        timeout_seconds: int = 60,
        validate: PageValidator | None = None,
    ) -> FlareSolverrSolution:
        async with self.batch() as fs:
            return await fs.get(url, timeout_seconds=timeout_seconds, validate=validate)

    async def post(
        self,
        url: str,
        *,
        post_data: str,
        timeout_seconds: int = 60,
        validate: PageValidator | None = None,
    ) -> FlareSolverrSolution:
        async with self.batch() as fs:
            return await fs.post(
                url,
                post_data=post_data,
                timeout_seconds=timeout_seconds,
                validate=validate,
            )

    async def close(self) -> None:
        self._closed = True
        idle_task = self._idle_task
        self._idle_task = None
        if idle_task is not None:
            idle_task.cancel()
            await asyncio.gather(idle_task, return_exceptions=True)
        async with self._lock:
            if self.enabled and self._session_id:
                await self._destroy_session(
                    "Bot 关闭", http_timeout=_CLOSE_DESTROY_TIMEOUT_SECONDS
                )
            if self._client is not None:
                await self._client.aclose()
                self._client = None

    async def _call(
        self, command: str, *, http_timeout: float, **params
    ) -> dict:
        if self._client is None:
            self._client = httpx.AsyncClient(trust_env=False)
        try:
            response = await self._client.post(
                self._endpoint,
                json={"cmd": command, **params},
                timeout=http_timeout,
            )
            data = response.json()
        except (httpx.ConnectError, httpx.RemoteProtocolError) as exc:
            raise _ConnectionDropped(str(exc)) from None
        except (httpx.HTTPError, ValueError):
            raise FlareSolverrError("FlareSolverr 连接失败或响应无效") from None

        if not isinstance(data, dict):
            raise FlareSolverrError("FlareSolverr 响应无效")
        if data.get("status") != "ok":
            # 服务异常可能含 URL、代理凭据或浏览器堆栈，仅输出归类后的原因。
            message = str(data.get("message", "")).lower()
            if command == "sessions.destroy" and "session doesn't exist" in message:
                return data
            if command not in ("request.get", "request.post"):
                raise FlareSolverrError(f"FlareSolverr 会话管理失败（{command}）")
            if any(
                marker in message
                for marker in (
                    "tab crashed",
                    "invalid session id",
                    "disconnected",
                    "no such window",
                    "chrome not reachable",
                    "not connected to devtools",
                )
            ):
                raise FlareSolverrError("浏览器崩溃或断连", recoverable=True)
            if "timeout after" in message:
                raise FlareSolverrError("页面处理超时", recoverable=True)
            if any(
                marker in message
                for marker in (
                    "captcha detected",
                    "challenge not solved",
                    "cloudflare has blocked",
                    "access denied",
                )
            ):
                raise FlareSolverrError("浏览器挑战未通过", recoverable=True)
            raise FlareSolverrError("FlareSolverr 页面处理异常", recoverable=True)
        if not response.is_success:
            raise FlareSolverrError("FlareSolverr API 请求失败")
        return data

    async def _ensure_session(self) -> None:
        data = await self._call(
            "sessions.list", http_timeout=_CONTROL_TIMEOUT_SECONDS
        )
        sessions = data.get("sessions")
        if not isinstance(sessions, list) or any(
            not isinstance(session, str) or not session for session in sessions
        ):
            raise FlareSolverrError("FlareSolverr 会话列表无效")

        if self._session_id and self._session_id in sessions:
            return

        self._session_id = str(uuid4())
        # 创建前先落盘；若创建中途进程被强杀，下次启动仍能识别并清理该 ID。
        self._save_state()
        created = await self._call(
            "sessions.create",
            http_timeout=_CREATE_TIMEOUT_SECONDS + 30,
            session=self._session_id,
        )
        if created.get("session") != self._session_id:
            raise FlareSolverrError("FlareSolverr 返回了不匹配的会话 ID")
        logger.info(f"[FlareSolverr] 创建共享会话 session={self._session_id}")

    async def _destroy_session(
        self, reason: str, *, http_timeout: float = _CONTROL_TIMEOUT_SECONDS
    ) -> bool:
        if not self._session_id:
            return True
        sid = self._session_id
        try:
            await self._call(
                "sessions.destroy", http_timeout=http_timeout, session=sid
            )
        except (FlareSolverrError, _ConnectionDropped) as exc:
            logger.warning(
                f"[FlareSolverr] 销毁会话失败 reason={reason} session={sid}: {exc}"
            )
            return False
        self._session_id = ""
        self._save_state()
        logger.info(f"[FlareSolverr] 已销毁会话 reason={reason} session={sid}")
        return True

    async def _replace_session(self, reason: str) -> None:
        # 先杀旧再建新，避免容器内短暂并存两个 Chromium 实例。
        if not await self._destroy_session(f"更换会话:{reason}"):
            raise FlareSolverrError("FlareSolverr 旧会话销毁失败")
        await self._ensure_session()

    async def _execute_once(
        self,
        command: str,
        *,
        url: str,
        timeout_seconds: int,
        post_data: str | None,
        validate: PageValidator | None,
    ) -> FlareSolverrSolution:
        await self._ensure_session()
        params: dict[str, object] = {
            "session": self._session_id,
            "url": url,
            "maxTimeout": timeout_seconds * 1000,
        }
        if post_data is not None:
            params["postData"] = post_data
        data = await self._call(
            command,
            http_timeout=timeout_seconds + 30,
            **params,
        )
        solution = data.get("solution")
        if not isinstance(solution, dict):
            raise FlareSolverrError("FlareSolverr 页面响应无效")
        html = solution.get("response")
        final_url = solution.get("url")
        status = solution.get("status", 0)
        if not isinstance(html, str):
            raise FlareSolverrError("页面响应为空", recoverable=True)
        if not isinstance(final_url, str):
            raise FlareSolverrError("页面地址缺失", recoverable=True)
        result = FlareSolverrSolution(
            html=html,
            url=final_url,
            status=status if isinstance(status, int) else 0,
        )
        if validate is not None:
            validate(result)
        return result

    async def _request_locked(
        self,
        command: str,
        *,
        url: str,
        timeout_seconds: int,
        post_data: str | None,
        validate: PageValidator | None,
    ) -> FlareSolverrSolution:
        if self._closed:
            raise FlareSolverrError("FlareSolverr 客户端已关闭")
        if not self.enabled:
            raise FlareSolverrError("未配置 FlareSolverr")

        async def run_with_reconnect() -> FlareSolverrSolution:
            try:
                return await self._execute_once(
                    command,
                    url=url,
                    timeout_seconds=timeout_seconds,
                    post_data=post_data,
                    validate=validate,
                )
            except _ConnectionDropped:
                # 兼容容器 PID 1 OOM 重启的短暂窗口，等待一次后重连。
                logger.warning(
                    f"[FlareSolverr] 连接中断，{_RECONNECT_DELAY_SECONDS}s 后重试一次"
                )
                await asyncio.sleep(_RECONNECT_DELAY_SECONDS)
                try:
                    return await self._execute_once(
                        command,
                        url=url,
                        timeout_seconds=timeout_seconds,
                        post_data=post_data,
                        validate=validate,
                    )
                except _ConnectionDropped:
                    raise FlareSolverrError("FlareSolverr 连接失败") from None

        try:
            return await run_with_reconnect()
        except FlareSolverrError as exc:
            if not exc.recoverable:
                raise
            logger.debug(
                f"[FlareSolverr] 首次请求失败，更换会话重试 reason={exc.reason}"
            )
            try:
                await self._replace_session(exc.reason)
                return await self._execute_once(
                    command,
                    url=url,
                    timeout_seconds=timeout_seconds,
                    post_data=post_data,
                    validate=validate,
                )
            except _ConnectionDropped:
                raise FlareSolverrError("FlareSolverr 连接失败") from None
            except FlareSolverrError as retry_exc:
                # 二次重试仍超时或卡在挑战页时，直接销毁会话，避免残废 Tab 持续空转 CPU 和内存。
                if retry_exc.recoverable:
                    await self._destroy_session(f"重试仍失败:{retry_exc.reason}")
                raise


flaresolverr = FlareSolverrClient(load_config("flaresolverr", _Config))
