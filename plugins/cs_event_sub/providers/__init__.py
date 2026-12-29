"""赛事数据源分发入口。"""

from __future__ import annotations

from plugins.cs_event_sub.config import plugin_config
from plugins.cs_event_sub.models import FetchError


def _create_client():
    # 按配置延迟导入：切到 5eplay 时不触发导入 hltv 与 flaresolverr，反之亦然。
    if plugin_config.provider == "5eplay":
        from plugins.cs_event_sub.providers.fivee.client import FiveEPlayClient

        return FiveEPlayClient()
    from plugins.cs_event_sub.providers.hltv.client import HLTVClient

    return HLTVClient()


provider_client = _create_client()

__all__ = ["FetchError", "provider_client"]
