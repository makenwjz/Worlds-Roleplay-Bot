"""角色扮演插件 — 启动时初始化数据库，注册消息处理器。"""
from nonebot import get_driver
from nonebot.plugin import require

from core import database

driver = get_driver()


@driver.on_startup
async def _init():
    await database.init_db()


from . import handlers  # noqa: E402, F401
from . import active_chat  # noqa: E402, F401
from . import submit  # noqa: E402, F401
from . import draw  # noqa: E402, F401
from . import video  # noqa: E402, F401
from . import summary  # noqa: E402, F401
from . import trpg  # noqa: E402, F401
from . import analyzer  # noqa: E402, F401
from . import liquid  # noqa: E402, F401
from . import huimou  # noqa: E402, F401
from . import demiurge  # noqa: E402, F401
from . import like_profile  # noqa: E402, F401
from . import fairy  # noqa: E402, F401
