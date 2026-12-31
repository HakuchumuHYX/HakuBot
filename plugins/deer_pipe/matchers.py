"""deer_pipe 插件命令处理器模块"""

from datetime import datetime

from nonebot import logger, on_command
from nonebot.adapters.onebot.v11 import Message, MessageEvent, MessageSegment
from nonebot.params import CommandArg
from nonebot.typing import T_State

from core.access import switch_rule
from core.cooldown import cooldown_remaining, mark_cooldown
from plugins.deer_pipe.config import config
from plugins.deer_pipe.constants import PLUGIN_ID
from plugins.deer_pipe.database import attend, attend_past, get_deer_map
from plugins.deer_pipe.image import render_calendar
from utils.logging import get_exc_desc
from utils.onebot.avatar import download_avatar
from utils.onebot.media import image_segment

# ==================== 参数校验规则 ====================


async def _optional_target_rule(
    state: T_State, arg: Message = CommandArg()
) -> bool:
    """只接受无参或单个 @ 某人，避免「鹿晗」「鹿肉」等日常文本误触发。"""
    at_targets: list[str] = []
    for seg in arg:
        if seg.type == "text":
            if seg.data.get("text", "").strip():
                return False
        elif seg.type == "at":
            qq = str(seg.data.get("qq", "")).strip()
            if not qq.isdecimal():
                return False
            at_targets.append(qq)
        else:
            return False
    if len(at_targets) > 1:
        return False
    state["deer_target"] = at_targets[0] if at_targets else None
    return True


async def _past_day_rule(state: T_State, arg: Message = CommandArg()) -> bool:
    """同时兼容「补鹿 12」和「补鹿12」，拒绝非数字文本。"""
    if any(seg.type != "text" for seg in arg):
        return False
    text = arg.extract_plain_text().strip()
    if not text.isdecimal():
        return False
    state["deer_day"] = int(text)
    return True


# ==================== 命令定义 ====================

deer = on_command(
    "🦌",
    aliases={"鹿"},
    rule=_optional_target_rule & switch_rule(PLUGIN_ID),
    priority=5,
    block=True,
)

deer_past = on_command(
    "补🦌",
    aliases={"补鹿"},
    rule=_past_day_rule & switch_rule(PLUGIN_ID),
    priority=5,
    block=True,
)

deer_calendar = on_command(
    "🦌历",
    aliases={"鹿历"},
    rule=_optional_target_rule & switch_rule(PLUGIN_ID),
    priority=5,
    block=True,
)


async def _fetch_avatar(user_id: str) -> bytes | None:
    try:
        return await download_avatar(int(user_id), size=640)
    except Exception as e:
        logger.warning(f"获取用户头像失败 (user_id={user_id}): {get_exc_desc(e)}")
        return None


# ==================== 命令处理器 ====================


@deer.handle()
async def handle_deer(event: MessageEvent, state: T_State):
    """处理签到命令"""
    caller_user_id = str(event.user_id)

    remaining_cd = cooldown_remaining(PLUGIN_ID, event)
    if remaining_cd > 0:
        await deer.finish(config.cd_message.format(remaining=remaining_cd))

    now = datetime.now()
    helped: str | None = state["deer_target"]
    if helped is not None:
        if not config.enable_help_deer:
            await deer.finish("帮他人签到功能已禁用")
        target_user_id = helped
        logger.info(f"用户 {caller_user_id} 帮 {target_user_id} 签到")
    else:
        target_user_id = caller_user_id
        logger.info(f"用户 {target_user_id} 签到")

    avatar = await _fetch_avatar(target_user_id)
    deer_map = await attend(target_user_id, now)
    mark_cooldown(PLUGIN_ID, event)

    reply = Message(MessageSegment.reply(event.message_id))
    if helped is not None:
        reply += MessageSegment.text("成功帮") + MessageSegment.at(target_user_id) + MessageSegment.text("🦌了")
    else:
        reply += MessageSegment.text(config.success_message)

    # 签到已经写库，日历渲染失败也要告诉用户签上了
    try:
        img = await render_calendar(now, deer_map, avatar)
    except Exception as e:
        logger.exception(f"签到日历渲染失败: {e}")
        await deer.finish(reply + MessageSegment.text("（日历图片生成失败）"))
    await deer.finish(reply + image_segment(img))


@deer_past.handle()
async def handle_deer_past(event: MessageEvent, state: T_State):
    """处理补签命令"""
    if not config.enable_past_deer:
        await deer_past.finish("补签功能已禁用")

    remaining_cd = cooldown_remaining(PLUGIN_ID, event)
    if remaining_cd > 0:
        await deer_past.finish(config.cd_message.format(remaining=remaining_cd))

    now = datetime.now()
    target_day: int = state["deer_day"]
    if target_day < 1 or target_day >= now.day:
        await deer_past.finish(config.invalid_date_message)

    target_user_id = str(event.user_id)
    avatar = await _fetch_avatar(target_user_id)
    logger.debug(f"用户 {target_user_id} 尝试补签 {now.month}月{target_day}日")

    success, deer_map = await attend_past(target_user_id, now, target_day)
    if success:
        mark_cooldown(PLUGIN_ID, event)

    reply = Message(MessageSegment.reply(event.message_id)) + MessageSegment.text(
        config.past_success_message if success else config.already_signed_message
    )
    try:
        img = await render_calendar(now, deer_map, avatar)
    except Exception as e:
        logger.exception(f"补签日历渲染失败: {e}")
        await deer_past.finish(reply + MessageSegment.text("（日历图片生成失败）"))
    await deer_past.finish(reply + image_segment(img))


@deer_calendar.handle()
async def handle_deer_calendar(event: MessageEvent, state: T_State):
    """处理查看日历命令"""
    caller_user_id = str(event.user_id)
    now = datetime.now()

    helped: str | None = state["deer_target"]
    if helped is not None:
        target_user_id = helped
        logger.debug(f"用户 {caller_user_id} 查看 {target_user_id} 的日历")
    else:
        target_user_id = caller_user_id
        logger.debug(f"用户 {target_user_id} 查看自己的日历")

    avatar = await _fetch_avatar(target_user_id)
    deer_map = await get_deer_map(target_user_id, now)

    try:
        img = await render_calendar(now, deer_map, avatar)
    except Exception as e:
        logger.exception(f"查看日历失败: {e}")
        await deer_calendar.finish("获取日历失败，请稍后重试")
    await deer_calendar.finish(Message(MessageSegment.reply(event.message_id)) + image_segment(img))
