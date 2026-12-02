# -*- coding: utf-8 -*-
"""test_integration.py —— 在机器人环境里实测打过补丁的检索链路。

不是测数据库，是测「插件里那两个函数确实能拿到 v2 切片并拼成证据块」。
必须在 /opt/qq-roleplay-bot 下、以 admin 身份运行（与生产一致）。
"""
import sys

sys.path.insert(0, "/opt/qq-roleplay-bot")
import nonebot  # noqa: E402

nonebot.init()
from plugins.roleplay import demiurge, huimou  # noqa: E402

print("lore_v2 可用：", huimou.lore_v2.available(), huimou.lore_v2.stats())
print()

cases = [
    ("gi", "钟离", huimou.collect_corpus_v2),
    ("gi", "若娜瓦", huimou.collect_corpus_v2),
    ("gi", "至冬", huimou.collect_corpus_v2),
    ("hsr", "流萤", demiurge.collect_local_v2),
    ("hsr", "翁法罗斯", demiurge.collect_local_v2),
    ("hsr", "星核猎手", demiurge.collect_local_v2),
]
for world, q, fn in cases:
    docs = fn([q], 6, 5000)
    tot = sum(len(d.get("content") or "") for d in docs)
    # 走真正的证据拼装函数（灰眸/德谬歌都用它）
    ev = huimou.build_evidence(docs, [], upstream_ok=True)
    top = docs[0] if docs else {}
    print("[%s] %-8s → %d 片 / %d 字符 → 证据块 %d 字符" % (world, q, len(docs), tot, len(ev)))
    print("      首条：%s（%s）" % ((top.get("file") or "")[:34], top.get("type") or ""))
    print("      %s…" % (top.get("content") or "").replace("\n", " ")[:96])
print()
print("=== 证据块样例（钟离，前 700 字）===")
docs = huimou.collect_corpus_v2(["钟离"], 6, 5000)
print(huimou.build_evidence(docs, [], upstream_ok=True)[:700])
