"""特化人格插件 — 通过专属指令唤醒的独立人格，走与角色扮演完全不同的管线。

唤醒：@机器人 唤醒：dk
沉睡：@机器人 沉睡
dk 模式下的 @/私聊消息走独立管线：专属人设、专属表情包（dk_ 前缀）、独立记忆。
dk 模式下群聊里没人理他，他也会按概率跳出来主动挑事。
"""
from nonebot import get_driver

from core import database

driver = get_driver()


@driver.on_startup
async def _init():
    await database.init_special_tables()
    await database.init_user_profiles_table()


from . import handlers  # noqa: E402, F401