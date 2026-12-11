from typing import Literal

from core.settings import ConfigModel, load_config
from utils.paths import PluginPaths

from pydantic import Field


class ChatConfig(ConfigModel):
    api_key: str
    base_url: str
    timeout: float
    model: str
    max_tokens: int | None
    # 采样温度，控制回复的随机性/创造性（0.0~2.0）
    temperature: float | None
    # 上游私有参数原样透传，例如 {"thinking": {"type": "enabled"}}
    extra_body: dict
    system_prompt: str
    # 底线规则：放在所有 system 消息之后，优先级高于人设和用户要求；留空则不注入
    bottom_line: str
    watermark: str
    # 图片回复的背景颜色，例如浅灰 #f8f9fa、绿豆沙色 #C7EDCC
    bg_color: str
    # 回复链历史的有效期，从回答发出时算起
    history_ttl_minutes: int = Field(ge=1)


class ImageConfig(ConfigModel):
    # 生图上游，三选一：
    #   openai —— 文生图走 images/generations，带参考图走 images/edits（multipart 上传）
    #   ark（火山方舟）—— 没有 edits，带参考图也走 generations，参考图放进 image 字段
    #   google（AI Studio）—— 走 Gemini 原生 generateContent，文生图和图生图同一个端点，
    #     参考图作为 inline_data part 追加。配置示例：
    #     {"provider": "google", "api_key": "<AI Studio API key>",
    #      "base_url": "https://generativelanguage.googleapis.com/v1beta",
    #      "model": "gemini-nano-banana-3", "size": "2K", "aspect_ratio": "16:9",
    #      "quality": null, "extra_body": {}}
    provider: Literal["openai", "ark", "google"]
    api_key: str
    base_url: str
    model: str
    # openai 是像素串（1024x1024），ark 是 "1.5K"/"2K"，google 是 imageSize（1K/2K/4K/8K）
    size: str | None
    # 只对 google 有效：画幅比例，如 1:1、16:9、9:16；留空则由模型自选
    aspect_ratio: str | None
    # 只对 google 有效：生图是否走模型自带的 Google Search grounding，生图和生图联网共用。
    # 关掉后生图不再联网，生图联网回退到自建流水线（搜资料 → 挑参考图 → 生成）
    search_grounding: bool = True
    quality: str | None  # standard, hd, medium；方舟和 google 没有这个参数，填 null
    # 上游私有参数原样透传：openai/ark 放请求体顶层，google 合并进 generationConfig。
    # google 下别填 temperature/topP/seed，模型会直接报 400
    extra_body: dict
    # Images API 没有 system 角色；该文本会作为中性默认指令放在用户需求之前
    prompt_prefix: str
    # 底线规则：追加在 prompt 最末尾，优先于用户需求和联网参考；留空则不追加
    bottom_line: str
    # 生图单独的读超时；经 cpa 反代时 generations 超过约 120s 会被 Cloudflare 以 524 断开
    timeout: float


class PluginConfig(ConfigModel):
    # 所有出网请求共用：两个模型、联网搜索、下载网图
    proxy: str | None
    search_timeout: float
    # Tavily: https://tavily.com/ ，生图联网找参考图（DeepSeek 搜索不返回图片）
    tavily_api_key: str
    # DeepSeek 开放平台: https://platform.deepseek.com/ ，联网搜索的网页结果；
    # 留空或不写时网页结果也走 Tavily
    deepseek_api_key: str = ""

    chat: ChatConfig
    image: ImageConfig


CONFIG_PATH = PluginPaths("ai_assistant").config / "config.json"

plugin_config = load_config("ai_assistant", PluginConfig)
