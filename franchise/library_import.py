"""franchise/library_import.py — 将既有官方导入人设卡纳入管线管理。

库中已经有一批星穹铁道 / 绝区零 / 邦多利等角色人设卡（来自 /root/*.json
官方导入，尚未打 franchise 标签）。本模块按 library 前缀打上 source 标签与
当前版本号，登记为 imported，使数据源中心能统计、展示它们，并参与运行时
世界观锚点注入。

说明：星铁/绝区零的官方站点不提供公开的角色数据 API（原神有 content_v2
角色频道，星铁/绝区零官网均为纯营销页；yatta 数据源对星铁/绝区零不可用），
因此这些角色暂不蒸馏官方语音，保留官方导入卡。若后续获得游戏客户端数据源，
再走与《原神》相同的蒸馏管线。
"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from franchise import db  # noqa: E402

# (library 前缀, source, canon_version, 说明)
RULES = [
    ("星穹铁道", "hsr", "4.4", "星穹铁道·官方导入卡（无语音源）"),
    ("绝区零", "zzz", "3.1", "绝区零·官方导入卡（无语音源）"),
    ("邦多利", "bandori", "", "邦多利·官方导入卡"),
    ("魔女审判", "original", "", "原创·魔女审判"),
    ("尼古喵喵", "original", "", "原创·尼古喵喵"),
]


def import_library() -> dict:
    """给库中既有官方导入人设卡打 source 标签。返回统计。"""
    db.migrate()
    conn = db._connect()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    stat = {"tagged": 0, "groups": []}
    logs = []
    for prefix, source, canon, note in RULES:
        rows = conn.execute(
            "SELECT id, name, library FROM personas WHERE source='' AND library LIKE ?",
            (f"%{prefix}%",),
        ).fetchall()
        n = len(rows)
        if n:
            conn.executemany(
                "UPDATE personas SET source=?, canon_version=?, sync_status='imported', "
                "last_synced_at=? WHERE id=?",
                [(source, canon, now, r[0]) for r in rows],
            )
            stat["tagged"] += n
            stat["groups"].append((prefix, source, n))
            logs.append((source, f"{prefix}({n}人)", note))
    # 兜底：其余未打标签的非原神卡 → original
    rest = conn.execute(
        "SELECT COUNT(*) FROM personas WHERE source='' AND library NOT LIKE '原神%'"
    ).fetchone()[0]
    if rest:
        conn.execute(
            "UPDATE personas SET source='original' WHERE source='' AND library NOT LIKE '原神%'"
        )
        stat["tagged"] += rest
        stat["groups"].append(("其余", "original", rest))
        logs.append(("original", f"其余({rest}人)", "原创·其余"))
    conn.commit()
    conn.close()
    for source, subj, note in logs:
        db.log_sync(source, "import", subj, "ok", note)
    return stat


if __name__ == "__main__":
    print(import_library())
