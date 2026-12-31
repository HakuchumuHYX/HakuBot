"""有大小上限的下载，代理模式显式指定，httpx 客户端按用途与代理隔离、统一关闭"""

import asyncio
import http.cookiejar
import os
import tempfile
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image

DEFAULT_TIMEOUT = httpx.Timeout(120.0, connect=30.0)
NetworkError = (httpx.HTTPError, asyncio.TimeoutError)
_clients: dict[tuple[str, str | None], httpx.AsyncClient] = {}


class _DummyCookieJar(http.cookiejar.CookieJar):
    """公共客户端不保留任何响应 Set-Cookie，避免跨请求串 Cookie。"""

    def extract_cookies(self, response, request):
        return


class HttpError(RuntimeError):
    def __init__(self, status_code=500, message=""):
        self.status_code = status_code
        self.message = message
        super().__init__(f"{status_code}: {message}")


class DownloadTooLarge(ValueError):
    pass


def make_timeout(total: float, connect: float | None = None) -> httpx.Timeout:
    return httpx.Timeout(total, connect=connect if connect is not None else total)


def normalize_proxy(proxy):
    if not proxy:
        return None
    proxy = str(proxy).strip()
    while proxy.startswith(("http://http://", "https://https://")):
        proxy = proxy.split("://", 1)[1]
    return proxy if "://" in proxy else f"http://{proxy}"


def get_effective_proxy(explicit_proxy=None):
    """None 沿用环境变量，False 强制直连，字符串指定代理"""
    if explicit_proxy is False:
        return None
    if explicit_proxy:
        return normalize_proxy(explicit_proxy)
    return next(
        (
            normalize_proxy(os.environ[k])
            for k in (
                "HTTPS_PROXY",
                "https_proxy",
                "HTTP_PROXY",
                "http_proxy",
                "ALL_PROXY",
                "all_proxy",
            )
            if os.environ.get(k)
        ),
        None,
    )


def get_http_client(
    namespace: str = "public", *, proxy=None
) -> httpx.AsyncClient:
    """按 (namespace, 有效代理) 复用 httpx.AsyncClient；默认跟随重定向。"""
    proxy_url = get_effective_proxy(proxy)
    key = (namespace, proxy_url)
    client = _clients.get(key)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            proxy=proxy_url,
            trust_env=False,
            timeout=DEFAULT_TIMEOUT,
            follow_redirects=True,
            cookies=_DummyCookieJar() if namespace == "public" else None,
        )
        _clients[key] = client
    return client


async def close_sessions():
    clients = tuple(_clients.values())
    _clients.clear()
    await asyncio.gather(*(c.aclose() for c in clients), return_exceptions=True)


_RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})


def _should_retry(exc, attempt, attempts):
    if isinstance(exc, HttpError) and exc.status_code not in _RETRYABLE_STATUSES:
        return False
    return attempt < attempts - 1


def _check_declared_length(headers, max_bytes: int) -> None:
    declared = headers.get("Content-Length", "")
    if declared.isdigit() and int(declared) > max_bytes:
        raise DownloadTooLarge(f"下载内容超过 {max_bytes} 字节上限")


async def download_bytes(
    url,
    *,
    proxy=None,
    headers=None,
    max_bytes=20 * 1024 * 1024,
    timeout=120,
    attempts=3,
):
    if max_bytes <= 0 or attempts < 1:
        raise ValueError("max_bytes 和 attempts 必须为正数")
    client = get_http_client(proxy=proxy)
    for attempt in range(attempts):
        try:
            async with client.stream(
                "GET", url, headers=headers, timeout=timeout
            ) as response:
                if response.status_code != 200:
                    raise HttpError(response.status_code, "下载失败")
                _check_declared_length(response.headers, max_bytes)
                chunks = []
                total = 0
                async for chunk in response.aiter_bytes(64 * 1024):
                    total += len(chunk)
                    if total > max_bytes:
                        raise DownloadTooLarge(f"下载内容超过 {max_bytes} 字节上限")
                    chunks.append(chunk)
                return b"".join(chunks)
        except (*NetworkError, HttpError) as exc:
            if not _should_retry(exc, attempt, attempts):
                raise
            await asyncio.sleep(2**attempt)


async def download_to_file(url, path, **options):
    """先流式写到临时文件再替换；失败或取消都不会截断目标文件"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    max_bytes = options.pop("max_bytes", 20 * 1024 * 1024)
    timeout = options.pop("timeout", 120)
    attempts = options.pop("attempts", 3)
    proxy = options.pop("proxy", None)
    statuses = options.pop("allowed_statuses", (200,))
    if max_bytes <= 0 or attempts < 1:
        raise ValueError("下载大小上限或重试次数无效")
    descriptor, name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    os.close(descriptor)
    client = get_http_client(proxy=proxy)
    try:
        for attempt in range(attempts):
            try:
                async with client.stream(
                    "GET", url, timeout=timeout, **options
                ) as response:
                    if response.status_code not in statuses:
                        raise HttpError(response.status_code, "下载失败")
                    _check_declared_length(response.headers, max_bytes)
                    size = 0
                    with open(name, "wb") as stream:
                        async for chunk in response.aiter_bytes(64 * 1024):
                            size += len(chunk)
                            if size > max_bytes:
                                raise DownloadTooLarge(
                                    f"下载内容超过 {max_bytes} 字节上限"
                                )
                            stream.write(chunk)
                os.replace(name, path)
                return path
            except (*NetworkError, HttpError) as exc:
                if not _should_retry(exc, attempt, attempts):
                    raise
                await asyncio.sleep(2**attempt)
    finally:
        Path(name).unlink(missing_ok=True)


@asynccontextmanager
async def temporary_download(url, *, ext="tmp", **options):
    descriptor, name = tempfile.mkstemp(suffix="." + ext.lstrip("."))
    os.close(descriptor)
    path = Path(name)
    try:
        await download_to_file(url, path, **options)
        yield path
    finally:
        path.unlink(missing_ok=True)


async def download_image(url, force_http=False, **options):
    if force_http and url.startswith("https://"):
        url = "http://" + url[8:]
    data = await download_bytes(url, **options)
    with Image.open(BytesIO(data)) as image:
        image.load()
        return image.copy()
