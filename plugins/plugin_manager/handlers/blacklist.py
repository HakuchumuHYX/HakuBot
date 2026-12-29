"""全局用户黑名单管理命令（仅超管可用，群聊私聊均可）"""

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message
from nonebot.params import CommandArg
from nonebot.permission import SUPERUSER

from core.access import (
    add_blacklist,
    blacklist,
    is_superuser,
    remove_blacklist,
)
from utils.onebot.messages import mentioned_users
from utils.onebot.rules import command_boundary

block_cmd = on_command(
    "拉黑",
    rule=command_boundary,
    permission=SUPERUSER,
    priority=5,
    block=True,
)
unblock_cmd = on_command(
    "取消拉黑",
    aliases={"解除拉黑"},
    rule=command_boundary,
    permission=SUPERUSER,
    priority=5,
    block=True,
)
list_blacklist_cmd = on_command(
    "查看黑名单",
    aliases={"黑名单"},
    rule=command_boundary,
    permission=SUPERUSER,
    priority=5,
    block=True,
)


def _parse_target(args: Message) -> str | None:
    """解析单个目标 QQ 号（支持 @某人 或纯数字 QQ 号）"""
    mentions = mentioned_users(args)
    text_parts = args.extract_plain_text().split()
    if mentions:
        if len(mentions) != 1 or text_parts:
            return None
        return str(mentions[0])
    if len(text_parts) == 1 and text_parts[0].isascii() and text_parts[0].isdigit():
        return text_parts[0]
    return None


@block_cmd.handle()
async def handle_block(args: Message = CommandArg()):
    user_id = _parse_target(args)
    if user_id is None:
        await block_cmd.finish("用法：拉黑 @某人或QQ号")
    if is_superuser(user_id):
        await block_cmd.finish("不能拉黑超级用户")
    if not add_blacklist(user_id):
        await block_cmd.finish(f"{user_id} 已在黑名单中")
    await block_cmd.finish(f"已拉黑 {user_id}")


@unblock_cmd.handle()
async def handle_unblock(args: Message = CommandArg()):
    user_id = _parse_target(args)
    if user_id is None:
        await unblock_cmd.finish("用法：取消拉黑 @某人或QQ号")
    if not remove_blacklist(user_id):
        await unblock_cmd.finish(f"{user_id} 不在黑名单中")
    await unblock_cmd.finish(f"已取消拉黑 {user_id}")


@list_blacklist_cmd.handle()
async def handle_list_blacklist(args: Message = CommandArg()):
    if args.extract_plain_text().strip() or mentioned_users(args):
        await list_blacklist_cmd.finish("用法：查看黑名单")
    if not blacklist:
        await list_blacklist_cmd.finish("黑名单为空")
    lines = ["当前黑名单：", *(f"- {uid}" for uid in sorted(blacklist))]
    await list_blacklist_cmd.finish("\n".join(lines))
