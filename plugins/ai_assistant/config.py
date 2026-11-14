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
    # 只影响带参考图的请求：openai 走 images/edits 上传文件；
    # ark（火山方舟）没有 edits，参考图以 data URL 放进 generations 的 image 字段
    provider: Literal["openai", "ark"]
    api_key: str
    base_url: str
    model: str
    size: str | None
    quality: str | None  # standard, hd, medium；方舟没有这个参数，填 null
    # 上游私有参数原样透传，例如方舟的 {"watermark": false}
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
