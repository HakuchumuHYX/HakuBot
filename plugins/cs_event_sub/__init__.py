"""
CS 赛事订阅插件入口
"""

import asyncio

from nonebot import get_driver, logger

from core.lifecycle import runtime, on_plugin_startup, on_plugin_shutdown

from plugins.cs_event_sub.data_manager import data_manager
from plugins.cs_event_sub.providers import provider_client
from plugins.cs_event_sub.scheduler import event_scheduler

# 导入即注册命令。
from plugins.cs_event_sub import commands as _commands  # noqa: F401


driver = get_driver()


@on_plugin_shutdown(driver, "cs_event_sub")
async def cleanup():
    """清理资源"""
    await provider_client.close()


async def _delayed_init():
    """延迟初始化，等待一段时间后再执行"""
    await asyncio.sleep(10)
    try:
        if data_manager.has_enabled_groups():
            await event_scheduler.auto_subscribe_big_events_if_due()
        await event_scheduler.daily_maintenance()
    except Exception:
        logger.exception("[CS_SUB] 启动初始化未完成，后续周期检查继续处理")
    event_scheduler.start()


@on_plugin_startup(driver, "cs_event_sub")
async def start_scheduler():
    runtime.spawn(_delayed_init(), name="cs_event_sub")
