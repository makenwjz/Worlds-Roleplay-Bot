#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NSFW 图站 —— 18+ 图片的独立访问入口。

════════ 为什么另建图站 ════════
压缩包在 QQ 群里有两个问题：
  ① 群文件对部分成员不可下载（权限/客户端限制）→「点击下载提示失效」
  ② 需要解压才能看图，手机上很麻烦

图站方案：
  · 生成的 18+ 图片存入独立目录
  · 群里只发一条短链接
  · 链接打开是网页，直接看图（不用解压、不用下载）

════════ 设计 ════════
· 独立端口 8899，不影响 8080 的管理后台
· 密码保护（避免链接被随意传播）
· 图片列表 + 详情页 + 原图下载
· 简易 Markdown 风格的提示词展示（方便复制复用）

════════ 安全 ════════
· 密码存在 settings 表（nsfw_site_password）
· 会话用签名 cookie，2 小时有效
· 图片链接带随机串，不可枚举
· 可随时在后台改密码或关闭站点
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import secrets
import sqlite3
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

BASE = "/opt/qq-roleplay-bot"
IMG_DIR = os.path.join(BASE, "data", "nsfw_site", "images")
META_FILE = os.path.join(BASE, "data", "nsfw_site", "meta.jsonl")
DB = os.path.join(BASE, "data", "bot.db")
PORT = 8899
DEFAULT_PASSWORD = "114514"
COOKIE_NAME = "nsfw_auth"
SESSION_TTL = 7200  # 2 小时

os.makedirs(IMG_DIR, exist_ok=True)


# ══════════════════════════════════════════════════
# 配置读取
# ══════════════════════════════════════════════════
def cfg(key: str, default: str = "") -> str:
    try:
        con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True, timeout=5)
        row = con.execute("select value from settings where key=?", (key,)).fetchone()
        con.close()
        return (row[0] if row and row[0] is not None else default) or default
    except Exception:
        return default


def password() -> str:
    return cfg("nsfw_site_password", DEFAULT_PASSWORD)


def secret() -> str:
    return cfg("nsfw_site_secret", "dsh-nsfw-site-secret-v1")


# ══════════════════════════════════════════════════
# 元数据
# ══════════════════════════════════════════════════
def load_meta() -> list[dict]:
    items = []
    if not os.path.exists(META_FILE):
        return items
    try:
        with open(META_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    items.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        pass
    items.sort(key=lambda x: x.get("ts", 0), reverse=True)
    return items


def append_meta(rec: dict) -> None:
    try:
        with open(META_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def scan_orphans() -> list[dict]:
    """把目录里没有元数据记录的图片也算进去（防止漏记）。"""
    known = {m.get("file") for m in load_meta()}
    out = []
    try:
        for fn in os.listdir(IMG_DIR):
            if fn in known:
                continue
            if not fn.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                continue
            p = os.path.join(IMG_DIR, fn)
            out.append({
                "file": fn, "ts": os.path.getmtime(p),
                "prompt": "", "original": "", "level": "nsfw", "size": os.path.getsize(p),
            })
    except Exception:
        pass
    return out


# ══════════════════════════════════════════════════
# 会话签名
# ══════════════════════════════════════════════════
def sign(ts: str) -> str:
    return hmac.new(secret().encode(), ts.encode(), hashlib.sha256).hexdigest()[:32]


def make_cookie() -> str:
    ts = str(int(time.time()))
    return "%s.%s" % (ts, sign(ts))


def check_cookie(raw: str) -> bool:
    if not raw or "." not in raw:
        return False
    ts, sig = raw.split(".", 1)
    if not hmac.compare_digest(sign(ts), sig):
        return False
    try:
        return (time.time() - int(ts)) < SESSION_TTL
    except Exception:
        return False


# ══════════════════════════════════════════════════
# HTML
# ══════════════════════════════════════════════════
STYLE = """
:root{--bg:#0f1117;--card:#181b24;--line:#262a36;--fg:#e6e8ee;--dim:#8b90a0;--acc:#6c8cff}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--fg);font-family:-apple-system,"Segoe UI",system-ui,sans-serif;
     line-height:1.6;padding:24px 16px}
.wrap{max-width:1100px;margin:0 auto}
h1{font-size:22px;font-weight:600;margin-bottom:6px}
.sub{color:var(--dim);font-size:13px;margin-bottom:24px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden;
      transition:.2s;display:block;color:inherit;text-decoration:none}
.card:hover{border-color:var(--acc);transform:translateY(-2px)}
.card img{width:100%;display:block;background:#000}
.meta{padding:10px 12px;font-size:12px;color:var(--dim)}
.meta b{color:var(--fg);font-weight:500}
.detail{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:20px;margin-bottom:20px}
.detail img{max-width:100%;border-radius:8px;display:block;margin:0 auto 20px}
pre{background:#0c0e13;border:1px solid var(--line);border-radius:8px;padding:14px;
    overflow-x:auto;font-size:12.5px;line-height:1.7;white-space:pre-wrap;word-break:break-word}
.label{font-size:12px;color:var(--dim);text-transform:uppercase;letter-spacing:.5px;
       margin:18px 0 8px}
.btn{display:inline-block;background:var(--acc);color:#fff;padding:9px 18px;border-radius:8px;
     text-decoration:none;font-size:14px;border:none;cursor:pointer}
.btn.ghost{background:transparent;border:1px solid var(--line);color:var(--fg)}
input[type=password],input[type=text]{background:#0c0e13;border:1px solid var(--line);
    border-radius:8px;padding:10px 14px;color:var(--fg);font-size:14px;width:100%;max-width:300px}
.row{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-top:12px}
.center{max-width:340px;margin:12vh auto;text-align:center}
.err{color:#ff6b6b;font-size:13px;margin-top:10px}
.tag{display:inline-block;background:#2a1a1a;color:#ff8f8f;font-size:11px;
     padding:2px 8px;border-radius:4px;margin-left:8px}
"""


def page(title: str, body: str, extra_head: str = "") -> str:
    return """<!DOCTYPE html><html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>%s</title><style>%s</style>%s</head><body>%s</body></html>""" % (
        html.escape(title), STYLE, extra_head, body)


def login_page(err: str = "") -> str:
    return page("需要验证", """
<div class="center">
  <h1>🔒 受限内容</h1>
  <p class="sub">本页面包含成人向内容，请输入访问密码</p>
  <form method="post" action="/login">
    <input type="password" name="pw" placeholder="访问密码" autofocus>
    <div class="row" style="justify-content:center">
      <button class="btn" type="submit">进入</button>
    </div>
    %s
  </form>
</div>""" % ('<div class="err">%s</div>' % html.escape(err) if err else ""))


def index_page(items: list[dict]) -> str:
    if not items:
        cards = '<p class="sub">还没有图片。</p>'
    else:
        cards = []
        for it in items:
            fn = it.get("file", "")
            ts = it.get("ts") or 0
            dt = datetime.fromtimestamp(ts).strftime("%m-%d %H:%M") if ts else "-"
            orig = (it.get("original") or "")[:40]
            cards.append(
                '<a class="card" href="/v/%s">'
                '<img src="/i/%s" loading="lazy" alt="">'
                '<div class="meta"><b>%s</b><br>%s</div></a>'
                % (quote(fn), quote(fn), html.escape(dt), html.escape(orig)))
        cards = '<div class="grid">%s</div>' % "".join(cards)

    return page("图站", """
<div class="wrap">
  <h1>🖼️ 成人向图站 <span class="tag">18+</span></h1>
  <p class="sub">共 %d 张 · 点击查看详情与提示词</p>
  %s
</div>""" % (len(items), cards))


def detail_page(it: dict, prev_next: tuple) -> str:
    fn = it.get("file", "")
    ts = it.get("ts") or 0
    dt = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else "-"
    prompt = it.get("prompt") or ""
    original = it.get("original") or ""
    level = it.get("level") or "nsfw"

    parts = ['<div class="wrap"><p><a class="btn ghost" href="/">← 返回列表</a></p>',
             '<div class="detail">',
             '<img src="/i/%s" alt="">' % quote(fn),
             '<div class="label">生成时间</div><div>%s</div>' % html.escape(dt),
             '<div class="label">分级</div><div>%s</div>' % html.escape(level)]
    if original:
        parts.append('<div class="label">原始描述</div><pre>%s</pre>' % html.escape(original))
    if prompt:
        parts.append('<div class="label">正向提示词（可复制复用）</div><pre>%s</pre>'
                     % html.escape(prompt))
    parts.append('<div class="row"><a class="btn" href="/d/%s" download>下载原图</a>'
                 '<a class="btn ghost" href="/i/%s" target="_blank">新窗口打开</a></div>'
                 % (quote(fn), quote(fn)))
    parts.append("</div></div>")
    return page("查看", "".join(parts))


# ══════════════════════════════════════════════════
# HTTP 处理器
# ══════════════════════════════════════════════════
def safe_join(name: str) -> str | None:
    """防目录穿越。"""
    name = unquote(name or "")
    if not name or "/" in name or "\\" in name or ".." in name:
        return None
    path = os.path.join(IMG_DIR, name)
    real = os.path.realpath(path)
    if not real.startswith(os.path.realpath(IMG_DIR) + os.sep):
        return None
    return real if os.path.isfile(real) else None


class Handler(BaseHTTPRequestHandler):
    server_version = "ImgSite/1.0"

    def log_message(self, fmt, *args):
        # 不打印到 stderr，避免刷屏
        pass

    # ── 工具 ──
    def _send(self, code: int, body: bytes, ctype="text/html; charset=utf-8",
              extra: list | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _html(self, body: str, code: int = 200):
        self._send(code, body.encode("utf-8"))

    def _authed(self) -> bool:
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            part = part.strip()
            if part.startswith(COOKIE_NAME + "="):
                return check_cookie(part[len(COOKIE_NAME) + 1:])
        return False

    def _need_auth(self):
        self._html(login_page(), 200)

    # ── GET ──
    def do_GET(self):
        u = urlparse(self.path)
        path = u.path

        # 登录页
        if path in ("/", "/index.html"):
            if not self._authed():
                return self._need_auth()
            items = load_meta() + scan_orphans()
            items.sort(key=lambda x: x.get("ts", 0), reverse=True)
            return self._html(index_page(items))

        # 详情
        if path.startswith("/v/"):
            if not self._authed():
                return self._need_auth()
            fn = unquote(path[3:])
            rec = next((m for m in load_meta() if m.get("file") == fn), None)
            if not rec:
                rec = next((m for m in scan_orphans() if m.get("file") == fn), None)
            if not rec:
                return self._html(page("404", '<div class="center"><h1>404</h1>'
                                              '<p class="sub">没有这张图</p></div>'), 404)
            return self._html(detail_page(rec, (None, None)))

        # 图片
        if path.startswith("/i/") or path.startswith("/d/"):
            # 图片本身也要求认证（但允许 <img> 带 cookie）
            if not self._authed():
                return self._send(403, b"forbidden", "text/plain")
            p = safe_join(path[3:])
            if not p:
                return self._send(404, b"not found", "text/plain")
            try:
                with open(p, "rb") as f:
                    data = f.read()
            except Exception:
                return self._send(500, b"read error", "text/plain")
            low = p.lower()
            ctype = ("image/png" if low.endswith(".png")
                     else "image/webp" if low.endswith(".webp")
                     else "image/jpeg")
            extra = []
            if path.startswith("/d/"):
                extra.append(("Content-Disposition",
                              'attachment; filename="%s"' % os.path.basename(p)))
            extra.append(("Cache-Control", "private, max-age=86400"))
            return self._send(200, data, ctype, extra)

        # 健康检查
        if path == "/healthz":
            return self._send(200, b"ok", "text/plain")

        return self._html(page("404", '<div class="center"><h1>404</h1></div>'), 404)

    # ── POST ──
    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/login":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n).decode("utf-8", "ignore")
                pw = parse_qs(raw).get("pw", [""])[0]
            except Exception:
                pw = ""
            if hmac.compare_digest(pw, password()):
                cookie = "%s=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Lax" % (
                    COOKIE_NAME, make_cookie(), SESSION_TTL)
                self.send_response(302)
                self.send_header("Location", "/")
                self.send_header("Set-Cookie", cookie)
                self.end_headers()
                return
            time.sleep(0.6)   # 简单防爆破
            return self._html(login_page("密码错误"), 401)
        return self._html(page("404", '<div class="center"><h1>404</h1></div>'), 404)


def main():
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    print("[imagesite] 监听 0.0.0.0:%d  目录=%s  密码=%s" % (PORT, IMG_DIR, password()))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
