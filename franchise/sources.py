"""franchise/sources.py — 各 IP 的数据源适配器。

统一接口（异步）：
  list_characters() -> list[dict]        全量角色目录
  get_detail(id)    -> dict              角色基础信息（含官方简介/天赋/命座）
  get_fetter(id)    -> dict              角色故事 + 官方语音台词（还原度金矿）
  get_version()     -> dict              当前版本（保鲜）

数据来源：
  gi.yatta.moe  = Project Amber，直接提取游戏客户端官方数据（零二创）
  api.lunaris.moe = 游戏客户端版本追踪
"""
import httpx
import json

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
DEFAULT_TIMEOUT = 25.0


class GenshinSource:
    name = "genshin"
    display = "原神"
    base = "https://gi.yatta.moe/api/v2/chs"
    version_url = "https://api.lunaris.moe/data/version.json"

    async def list_characters(self) -> list:
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, headers=UA) as c:
            r = await c.get(f"{self.base}/avatar", params={"query": ""})
            r.raise_for_status()
            return list(r.json()["data"]["items"].values())

    async def get_detail(self, avatar_id) -> dict:
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, headers=UA) as c:
            r = await c.get(f"{self.base}/avatar/{avatar_id}")
            r.raise_for_status()
            return r.json()["data"]

    async def get_fetter(self, avatar_id) -> dict:
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, headers=UA) as c:
            r = await c.get(f"{self.base}/avatarFetter/{avatar_id}")
            if r.status_code == 404:
                return {}  # 该角色无故事/语音数据（如旅行者变体）
            r.raise_for_status()
            return r.json()["data"]

    async def get_version(self) -> dict:
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, headers=UA) as c:
            r = await c.get(self.version_url)
            r.raise_for_status()
            return r.json()

    def find_character(self, chars: list, query: str):
        q = query.strip()
        if not q:
            return None
        for c in chars:
            if c.get("name") == q:
                return c
        ql = q.lower()
        for c in chars:
            if ql in c.get("name", "").lower() or ql in c.get("route", "").lower():
                return c
        return None


class StarRailSource:
    """星穹铁道：yatta 数据源（与 Project Amber 同源的游戏客户端官方数据）。
    /api/v2/cn/everything  = 全量目录（95 名角色）
    /api/v2/cn/avatar/{id} = 角色详情（命途/属性/派系/声优/官方语音/官方故事）
    """
    name = "hsr"
    display = "星穹铁道"
    base = "https://sr.yatta.moe/api/v2/cn"
    _cache: dict = {}

    async def _fetch(self, path: str):
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, headers=UA) as c:
            r = await c.get(f"{self.base}{path}", params={"vh": "44F1"})
            if r.status_code == 404:
                return None
            r.raise_for_status()
            d = r.json()
            return d.get("data") if d.get("response") == 200 else None

    async def list_characters(self) -> list:
        data = await self._fetch("/everything")
        if not isinstance(data, list):
            raise RuntimeError("星铁数据源返回异常（everything）")
        return [
            {"id": x["id"], "name": x["name"], "route": x.get("route", "")}
            for x in data if x.get("type") == "avatar"
        ]

    async def get_detail(self, avatar_id) -> dict:
        if avatar_id in self._cache:
            return self._cache[avatar_id]
        d = await self._fetch(f"/avatar/{avatar_id}")
        if not isinstance(d, dict):
            raise RuntimeError(f"星铁角色详情异常 id={avatar_id}")
        fetter = d.get("fetter", {}) or {}
        types = d.get("types", {}) or {}
        combat = (types.get("combatType") or {}).get("name", "")
        path = (types.get("pathType") or {}).get("name", "")
        detail = {
            "id": d.get("id"), "name": d.get("name"),
            "element": combat,           # 星铁"属性"（雷/火/冰…）
            "path": path,                # 命途（虚无/巡猎…）
            "region": fetter.get("faction", ""),  # 派系（星核猎手…）→ 角色库
            "fetter": {
                "title": "",                          # 星铁无"称号"字段
                "native": fetter.get("faction", ""),
                "detail": fetter.get("description", ""),
                "cv": fetter.get("cv", {}) or {},
            },
        }
        self._cache[avatar_id] = detail
        return detail

    async def get_fetter(self, avatar_id) -> dict:
        detail = await self.get_detail(avatar_id)
        d = await self._fetch(f"/avatar/{avatar_id}")
        script = (d or {}).get("script", {}) or {}
        quotes = {}
        for i, v in enumerate(script.get("voice", []) or []):
            if v.get("text"):
                quotes[str(i)] = {"title": v.get("title", ""), "text": v.get("text", ""),
                                  "audio": v.get("audio")}
        story = {}
        for i, s in enumerate(script.get("story", []) or []):
            if s.get("text"):
                story[str(i)] = {"title": s.get("title", ""), "text": s.get("text", "")}
        return {"quotes": quotes, "story": story, "detail": detail["fetter"]["detail"]}

    async def get_version(self) -> dict:
        # 从官网标题解析当前版本（如 "4.4全新版本"）
        import re
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, headers=UA, follow_redirects=True) as c:
            try:
                r = await c.get("https://sr.mihoyo.com/")
                r.raise_for_status()
                m = re.search(r"(\d+\.\d+)[^<]{0,6}全新版本", r.text)
                version = m.group(1) if m else "4.4"
            except Exception:
                version = "4.4"
        return {"version": version, "versions": [version]}

    def find_character(self, chars: list, query: str):
        q = query.strip()
        if not q:
            return None
        for c in chars:
            if c.get("name") == q:
                return c
        ql = q.lower()
        for c in chars:
            if ql in c.get("name", "").lower() or ql in (c.get("route") or "").lower():
                return c
        return None


class ZenlessSource:
    """绝区零：米哈游官方内容 API（zzz.mihoyo.com 官网数据源，官方正版）。
    getContentList?iChanId=272 = 全量角色（60 名，含全名/声优/属性/签名台词/官方介绍）
    """
    name = "zzz"
    display = "绝区零"
    base = "https://api-takumi-static.mihoyo.com/content_v2_user/app/706fd13a87294881"
    UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    _list: list | None = None

    async def _raw_list(self) -> list:
        if self._list is not None:
            return self._list
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, headers=self.UA) as c:
            r = await c.get(f"{self.base}/getContentList", params={
                "iChanId": "272", "iPageSize": "200", "iPage": "1", "sLangKey": "zh-cn",
            })
            r.raise_for_status()
            d = r.json()
            lst = (d.get("data") or {}).get("list") or []
            self._list = lst
            return lst

    async def list_characters(self) -> list:
        raw = await self._raw_list()
        out = []
        for it in raw:
            title = (it.get("sTitle") or "").replace("【角色介绍】", "").strip()
            if not title:
                continue
            out.append({"id": it.get("iInfoId"), "name": title, "route": title})
        return out

    @staticmethod
    def _parse_ext(it: dict) -> dict:
        ext = {}
        try:
            ext = json.loads(it.get("sExt") or "{}")
        except Exception:
            pass
        return ext

    async def get_detail(self, avatar_id) -> dict:
        raw = await self._raw_list()
        it = next((x for x in raw if str(x.get("iInfoId")) == str(avatar_id)), None)
        if not it:
            raise RuntimeError(f"绝区零角色不存在 id={avatar_id}")
        ext = self._parse_ext(it)
        prop1 = ""
        for k, v in ext.items():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                fn = str(v[0].get("name", ""))
                if fn in ("风", "火", "水", "冰", "雷", "电", "物理", "以太", "灼烧"):
                    prop1 = fn
                    break
        role = ""
        for k, v in ext.items():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                rn = str(v[0].get("name", ""))
                if rn in ("强攻", "击破", "异常", "支援", "防护", "速切", "主控"):
                    role = rn
                    break
        return {
            "id": it.get("iInfoId"), "name": it.get("sTitle", "").replace("【角色介绍】", "").strip(),
            "element": prop1,               # 属性
            "role": role,                   # 定位
            "region": "",                   # 绝区零无派系字段（有阵营但官网未提供）
            "fetter": {
                "title": "",                # 无称号
                "native": "",
                "detail": ext.get("chara-line", ""),
                "cv": {
                    "CV_CN": ext.get("chara-cv1-name", ""),
                    "CV_JP": ext.get("chara-cv2-name", ""),
                },
            },
            "_ext": ext,
        }

    async def get_fetter(self, avatar_id) -> dict:
        detail = await self.get_detail(avatar_id)
        raw = await self._raw_list()
        it = next((x for x in raw if str(x.get("iInfoId")) == str(avatar_id)), None)
        ext = self._parse_ext(it or {})
        import re as _re
        content = _re.sub(r"<[^>]+>", "\n", it.get("sContent") or "")
        content = _re.sub(r"\n{2,}", "\n", content).strip()
        quotes = {}
        if ext.get("chara-line"):
            quotes["0"] = {"title": "签名台词", "text": ext["chara-line"]}
        if content:
            # 介绍引用块（官方文案），作为对话风格素材
            quotes["1"] = {"title": "角色介绍", "text": content[:500]}
        story = {}
        if content:
            story["0"] = {"title": "角色介绍", "text": content[:1200]}
        return {"quotes": quotes, "story": story,
                "detail": detail["fetter"]["detail"]}

    async def get_version(self) -> dict:
        import re as _re
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, headers=self.UA, follow_redirects=True) as c:
            try:
                r = await c.get("https://zzz.mihoyo.com/")
                r.raise_for_status()
                m = _re.search(r"(\d+\.\d+)[^<]{0,6}全新版本", r.text)
                version = m.group(1) if m else "3.1"
            except Exception:
                version = "3.1"
        return {"version": version, "versions": [version]}

    def find_character(self, chars: list, query: str):
        q = query.strip()
        if not q:
            return None
        for c in chars:
            if c.get("name") == q:
                return c
        ql = q.lower()
        for c in chars:
            if ql in c.get("name", "").lower():
                return c
        return None


# 扩展点：星铁/绝区零/邦多利 沿用同一接口即可（各自的数据源不同）
SOURCES = {
    "genshin": GenshinSource(),
    "hsr": StarRailSource(),
    "zzz": ZenlessSource(),
}
