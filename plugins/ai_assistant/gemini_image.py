"""Gemini（Google AI Studio）生图：原生 generateContent 协议

文生图和图生图是同一个端点，参考图作为 inline_data part 追加在提示词后面。
"""

import base64
from dataclasses import dataclass, field
from typing import Any

import httpx

from utils.llm.client import LLMClientConfig


@dataclass
class GeminiImage:
    image_url: str
    # grounding 模式下模型实际搜的关键词
    queries: list[str] = field(default_factory=list)
    # grounding 模式下的来源：(标题, 链接)
    sources: list[tuple[str, str]] = field(default_factory=list)


class ImageUpstreamError(RuntimeError):
    """生图上游返回了错误状态，或者压根没返回图片。

    status_code 为 None 表示请求成功但没有图片（多半被安全策略拦了）。
    """

    def __init__(self, status_code: int | None, message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(message)


def _generation_config(
    *,
    aspect_ratio: str | None,
    image_size: str | None,
    extra_body: dict[str, Any] | None,
) -> dict[str, Any]:
    """Gemini 的私有参数都放在 generationConfig 下"""
    config: dict[str, Any] = {"responseModalities": ["TEXT", "IMAGE"]}
    image_config: dict[str, Any] = {}
    if aspect_ratio:
        image_config["aspectRatio"] = aspect_ratio
    if image_size:
        image_config["imageSize"] = image_size
    if extra_body:
        extra = dict(extra_body)
        # extra_body 里的 imageConfig 与配置项合并，不整体覆盖
        extra_image = extra.pop("imageConfig", None)
        config.update(extra)
        if extra_image:
            image_config.update(extra_image)
    if image_config:
        config["imageConfig"] = image_config
    return config


def _error_message(response: httpx.Response) -> str:
    try:
        error = response.json().get("error") or {}
    except ValueError:
        return response.text[:200]
    return str(error.get("message") or response.text[:200])


def _image_data(payload: dict[str, Any]) -> str:
    """从响应里取出第一张图片的 base64；没有图片时抛错"""
    texts: list[str] = []
    finish_reason = ""
    for candidate in payload.get("candidates") or []:
        finish_reason = finish_reason or str(candidate.get("finishReason") or "")
        for part in (candidate.get("content") or {}).get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data") or {}
            if inline.get("data"):
                return str(inline["data"])
            if part.get("text"):
                texts.append(str(part["text"]))

    details = []
    block_reason = (payload.get("promptFeedback") or {}).get("blockReason")
    if block_reason:
        details.append(f"blockReason={block_reason}")
    if finish_reason:
        details.append(f"finishReason={finish_reason}")
    if texts:
        details.append(texts[0][:100])
    message = "上游没有返回图片"
    if details:
        message += "：" + "，".join(details)
    raise ImageUpstreamError(None, message)


def _grounding(payload: dict[str, Any]) -> tuple[list[str], list[tuple[str, str]]]:
    """取出 grounding 的搜索关键词和来源；没开 grounding 时都是空的"""
    queries: list[str] = []
    sources: list[tuple[str, str]] = []
    seen: set[str] = set()
    for candidate in payload.get("candidates") or []:
        metadata = candidate.get("groundingMetadata") or {}
        queries.extend(str(query) for query in metadata.get("webSearchQueries") or [])
        for chunk in metadata.get("groundingChunks") or []:
            web = chunk.get("web") or {}
            uri = web.get("uri")
            if not uri or uri in seen:
                continue
            seen.add(str(uri))
            sources.append((str(web.get("title") or uri), str(uri)))
    return queries, sources


async def gemini_image_generation(
    config: LLMClientConfig,
    *,
    prompt: str,
    images: list[tuple[str, bytes, str]] | None = None,
    aspect_ratio: str | None = None,
    image_size: str | None = None,
    extra_body: dict[str, Any] | None = None,
    search: bool = False,
) -> GeminiImage:
    """调用 Gemini 生图。

    search=True 时挂上 google_search 工具，模型自己搜索资料再出图。
    """
    parts: list[dict[str, Any]] = [{"text": prompt}]
    for _, content, mime_type in images or []:
        parts.append(
            {
                "inline_data": {
                    "mime_type": mime_type,
                    "data": base64.b64encode(content).decode("ascii"),
                }
            }
        )

    body = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": _generation_config(
            aspect_ratio=aspect_ratio, image_size=image_size, extra_body=extra_body
        ),
    }
    if search:
        # 原生 grounding：模型自己决定搜什么、用哪些网图，不用我们拼
        body["tools"] = [{"google_search": {}}]
    url = f"{config.base_url.rstrip('/')}/models/{config.model}:generateContent"
    headers = {"x-goog-api-key": config.api_key}

    async with httpx.AsyncClient(proxy=config.proxy, timeout=config.timeout) as client:
        response = await client.post(url, json=body, headers=headers)

    if response.status_code >= 400:
        raise ImageUpstreamError(response.status_code, _error_message(response))

    payload = response.json()
    queries, sources = _grounding(payload)
    return GeminiImage(
        image_url=f"base64://{_image_data(payload)}",
        queries=queries,
        sources=sources,
    )
