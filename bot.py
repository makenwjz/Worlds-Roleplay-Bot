"""QQ 角色扮演机器人 — 入口文件。"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import nonebot
from nonebot.adapters.onebot.v11 import Adapter as OneBotV11Adapter

nonebot.init()

# ── 业务 logger 接线（2026-11-24）──
# ⚠️ 问题：.env 里写着 LOG_LEVEL=INFO，但 nonebot 只给自己的 logger 挂了 handler，
#   业务模块的 logger 既没有 handler，root 又是 WARNING —— 于是：
#       logger.info("[灰眸] 关键词：域=%s 词=%s", ...)   → 全丢
#       logger.info("[灰眸] agent：%d 轮 / %d 次工具 / %.1fs") → 全丢
#   实测 7 天内 0 条灰眸运行日志，出问题根本没法查。
#   这里给业务 logger 统一挂一个 StreamHandler（走 systemd journal），
#   并把级别降到 INFO。只影响这些前缀，不动 nonebot 自己的日志。
import logging as _logging

for _name in ("huimou", "huimou.lore_v2", "huimou.agent", "huimou.tools",
              "huimou.evidence", "lore_v2", "agent", "demiurge", "fairy", "draw", "prompt_gen", "latent_draw", "gemini_draw", "char_lookup", "user_tracker", "favorability"):
    _lg = _logging.getLogger(_name)
    _lg.setLevel(_logging.INFO)
    if not _lg.handlers:
        _h = _logging.StreamHandler()
        _h.setFormatter(_logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"))
        _lg.addHandler(_h)
        _lg.propagate = False      # 避免和 root 重复输出

# 注册 OneBot v11 适配器（WebSocket 反向连接）
nonebot.get_driver().register_adapter(OneBotV11Adapter)

# 挂载 Web 管理后台到 FastAPI 实例
from web_admin import setup as setup_web
setup_web()


# 加载机器人插件
nonebot.load_from_toml("pyproject.toml")

if __name__ == "__main__":
    nonebot.run()
