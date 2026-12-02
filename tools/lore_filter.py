# -*- coding: utf-8 -*-
"""「只要剧情、世界观」过滤器。

用户 2026-09-28 指令：「我只要剧情，世界观等相关，游戏机制养成方面不需要，
也可以找一些考据进行交叉学习和建立库」。

B站Wiki 的页面被我的清洗器转成了「键：值 + 正文」的行式文本，所以过滤分两层：

  1. **字段层**：丢掉数值/养成字段（奖励、获取方式、效果、行迹、稀有度、实装版本…），
     留下叙事字段（任务描述、剧情内容、书籍正文、角色语音、物品介绍…）。
     —— 注意「介绍 / 描述」一定要留：星铁里材料、光锥、碟片的介绍本身就是世界观原文
     （例如「暮晖烬蕾」的介绍是一整段黑日狮鹫的世设）。
  2. **页面层**：整页丢掉的只有真正的机制页 —— 版本前瞻、活动日历、一览表、攻略、配队。

字段被丢之后，如果一页剩下的内容太短，整页也丢掉（敌人数值页就是这样被自然淘汰的）。
"""
from __future__ import annotations

import re

# 数值 / 养成 / 玩法字段：整行丢掉
DROP_KEYS = {
    # 奖励与解锁
    "奖励", "任务奖励", "活动奖励", "奖励内容", "任务条件", "参与条件", "开放等级", "推荐等级",
    "解锁条件", "前置条件", "获取方式", "获取途径", "获取", "获得方式", "兑换", "售价", "价格",
    "购买", "消耗", "掉落", "掉落物",
    # 数值与养成
    "稀有度", "品质", "星级", "属性", "元素属性", "效果", "数值", "面板", "命途材料", "命途",
    "命途1", "命途2", "命途1需求", "命途2需求", "晋阶", "行迹", "行迹材料", "突破", "强化",
    "升级", "等级", "精炼", "叠影", "星魂", "星魂TAG", "命座", "TAG", "技能", "终结技",
    "战技", "天赋", "秘技", "普攻", "额外能力",
    # 元信息（半机制半管理，留着只占 token）
    "实装版本", "所属版本", "所属", "编号", "分类", "类型", "模式", "系列", "系列事件",
    "差分宇宙", "货币战争", "模拟宇宙", "获取途径说明", "相关成就", "成就", "未完善",
    "开始", "开始时间", "结束时间", "活动时间", "上线时间", "时间", "难度", "版本",
    "图片", "图标", "语音文件", "语音内容日语", "语音内容英语", "语音内容韩语",
    "默认显示", "默认折叠", "互动语音", "显示内容", "位置", "所在地", "地图",
    # 版本更新专题里的补偿/维护块（2026-11-07 放开「更新专题」后配套加）
    "补偿内容", "停服更新补偿", "问题修复补偿", "补偿范围", "领取时间",
    "停服维护补偿", "更新方式", "更新补偿", "修复内容", "优化内容",
    # 站点维护噪声
    "手机用户横屏使用更爽哦", "编辑", "查看", "刷新", "宽度",
    # 原神 wiki 角色页的数值表 —— 钟离那页整屏都是这些，不清掉整页会被判成数据页
    "生命上限", "攻击力", "防御力", "元素充能效率", "暴击率", "暴击伤害", "元素精通",
    "治疗加成", "受治疗加成", "护盾强效", "装备", "英文名称", "实装日期", "限定",
    "神之眼描述", "特殊料理", "info", "TAG", "突破材料", "天赋材料", "周本材料",
    "圣遗物推荐", "武器推荐", "配队推荐", "命之座", "技能升级", "属性成长",
}

# 纯数字/符号行（数值表的碎行）
_NUMLINE_RE = re.compile(r"^[\d\s%./+·,，、\-—~()（）]+$")
# 「20生命上限：3948」这种带数字前缀的键
_NUMKEY_RE = re.compile(r"^\d+\+?[^：:]{0,8}[：:]")

# 表格残留的样式碎片，单独丢
JUNK_LINES = {"蓝色", "黄色", "绿色", "红色", "橙色", "紫色", "灰色", "白色", "黑色",
              "宽度：100%", "width：100%", "100%", "center", "left", "right"}

# 一眼就知道是机制/资讯的整页，直接丢
DROP_TITLE_RE = re.compile(
    r"(前瞻直播|特别节目|前瞻节目|前瞻简报|"
    r"攻略|配队|强度|节奏榜|抽取建议|速刷|打法|阵容|心得|满星|速通|"
    r"一览|列表$|兑换清单|材料表|"
    r"教程$|^教程：|编辑器|编辑工具|编辑指南|图鉴工具|搭建指南|使用说明|"
    r"^\d+\.\d+版(?!本.{0,10}更新专题)|"
    r"^卡池|^卡牌：|^图纸：|^元素附着论|^角色数据|^周游百宝|^声骸|"
    r"民居|古宅|家具|摆设|宅邸|庭院|洞天|尘歌壶|建筑$|"
    r"祝福$|方程$|奇物$|加权奇物$|货币战争)")

# 标题里至少要有两个汉字 —— 玩家自建的「0人」「2.8」这类页面全被这条挡掉
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# 这些页哪怕内容很长也丢（纯玩法 / 结构化数据）
DROP_TITLE_EXACT = {
    "消耗品一览", "遗器一览", "光锥一览", "材料一览", "模拟宇宙", "货币战争",
    "祝福", "方程", "奇物", "加权奇物", "遗器", "光锥", "行迹材料", "合成",
    "创建新页面", "加载中", "活动任务", "日常任务", "编辑帮助", "首页", "公告",
    "Wiki", "关于", "免责声明", "沙盒", "沙盒2", "沙盒3", "测试页面",
}
# 这些命名空间不是条目正文
DROP_TITLE_PREFIX = ("Data:", "Data talk:", "模块:", "模板:", "沙盒", "MediaWiki:",
                     "Widget:", "User:", "用户:", "分类:", "Category:")

_KEY_RE = re.compile(r"^([^：:\n]{1,10})[：:]\s*(.*)$")
_NUM_RE = re.compile(r"^[\d\s%/\-+.,，。、（）()]*$")


def _is_signal_page(title: str) -> bool:
    t = (title or "").strip()
    if t.startswith(DROP_TITLE_PREFIX):
        return False
    if t in DROP_TITLE_EXACT:
        return False
    if DROP_TITLE_RE.search(t):
        return False
    if len(_CJK_RE.findall(t)) < 2:
        return False
    return True


def lore_only(text: str) -> str:
    """字段层过滤：去掉数值/养成字段及其紧跟的碎行。

    注意 `skipping` **不能**被空行清掉：奖励块长这样 ——
        「奖励：星琼 / 40 /（空行）/ 漫游指南 / 5 /（空行）/ 《一页永恒》 / 1 / 信用点 / 82000」
    空行一清，后面的碎行就全漏回来了（第一版就是这么漏的）。
    只有遇到「新的键行」或「像正文的长句」才算这个字段结束。
    """
    out: list[str] = []
    skipping = False
    for ln in (text or "").split("\n"):
        s = ln.strip()
        if not s:
            out.append("")
            continue
        if s in JUNK_LINES or _NUMLINE_RE.match(s):
            continue                      # 纯数字/符号行 = 数值表的碎行
        m = _KEY_RE.match(s)
        if m:
            key = m.group(1).strip()
            if key in DROP_KEYS or _NUMKEY_RE.match(s):
                skipping = True          # 这个字段的后续碎行也要跟着丢
                continue
            skipping = False
            out.append(s)
            continue
        if skipping and (len(s) <= 24 or _NUM_RE.match(s)):
            continue                      # 「40 / 漫游指南 / 信用点 / 82000」这类碎行
        skipping = False                  # 出现长句 = 正文开始了
        out.append(s)
    t = "\n".join(out)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def filter_page(title: str, text: str, *, min_chars: int = 110) -> str | None:
    """返回该保留的正文；不需要的返回 None。

    两条页面级判据（都是拿真实误判换来的）：
      · **至少得有一句像样的散文**：敌人数值页过滤完只剩「名称 / 分类 / 类型」，
        而 NPC、书籍、任务页总有大段叙述 —— 这条比单纯卡字数准得多。
      · **下限 110 字**：原神站上「全蒙德最温柔的人！琴团长个人线剧情(86 字)」
        这种玩家自建小页特别多，塞进库里只会污染检索。
        但别再往上加了 —— 试过 160，崩铁那边直接掉了 28%（书籍残页、短对话
        本来就是 100 出头），那是把有用的东西一起扔了。
    """
    if not _is_signal_page(title):
        return None
    t = lore_only(text)
    body = re.sub(r"\s", "", t)
    # 尘歌壶摆设（不惧潮湿的蒙德公寓、璃月民房-「梁悬千石」这类）：
    # 标题规则抓不全，但它们正文里一定带「负荷 / 洞天仙力 / 洞天百宝」这些词，
    # 而且都很短 —— 用内容特征兜住。
    if len(body) < 600 and any(k in t for k in ("负荷", "洞天仙力", "洞天百宝", "摆设上限")):
        return None
    if len(body) < min_chars:
        return None
    lines = [x.strip() for x in t.split("\n") if x.strip()]
    if not any(len(x) >= 25 for x in lines):        # 一句像样的散文都没有 → 判为数据页
        return None
    if lines:
        short = sum(1 for x in lines if len(x) <= 12)
        # 「绝大多数是短行」只在小页上才判死。原神角色页前面挂着整屏数值表，
        # 用 0.6 一刀切会把钟离这种正条目也毙掉 —— 那正是第一版的坑。
        if len(lines) >= 25 and short / len(lines) > 0.6 and len(body) < 2500:
            return None
    return t


if __name__ == "__main__":
    import sys
    sys.path.insert(0, "/opt/qq-roleplay-bot")
    import sqlite3
    from core import hsr_corpus

    db = sys.argv[1] if len(sys.argv) > 1 else hsr_corpus.DB
    con = sqlite3.connect(db)
    rows = list(con.execute("select path, name, content from docs"))
    keep = drop = trim = 0
    for path, name, content in rows:
        new = filter_page(name, content)
        if new is None:
            drop += 1
        else:
            if len(new) != len(content):
                trim += 1
            keep += 1
    print("原 %d 篇 → 保留 %d（其中收紧过 %d）/ 丢弃 %d" % (len(rows), keep, trim, drop))
