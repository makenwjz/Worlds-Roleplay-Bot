#!/usr/bin/env python3
"""自动健康巡检：检查主模型 / Agent / Gemini 画图 / OneBot 在线 / 磁盘与内存，写入报告并在异常时私聊告警。"""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime
import httpx

DB_PATH = "/opt/qq-roleplay-bot/data/bot.db"
REPORT_PATH = "/opt/qq-roleplay-bot/data/health_report.json"
ALERT_QQ = "195423626"


def run_check(notify: bool = False) -> dict:
    c = sqlite3.connect(DB_PATH, timeout=15)
    s = dict(c.execute("SELECT key, value FROM settings").fetchall())
    c.close()

    checks = []
    alerts = []

    def add(name: str, ok: bool, detail: str, severity: str = "warn"):
        checks.append({"name": name, "ok": ok, "detail": detail})
        if not ok:
            alerts.append(f"[{severity.upper()}] {name}: {detail}")

    # 1) Disk & Memory
    du = shutil.disk_usage("/")
    dpct = round(du.used * 100.0 / du.total, 1)
    add("系统磁盘", dpct < 85.0, f"{dpct}% ({du.free/(1024**3):.1f} GB 可用)", "high")

    mem = {}
    with open("/proc/meminfo", encoding="utf-8") as f:
        for ln in f:
            p = ln.split()
            if len(p) >= 2:
                mem[p[0].rstrip(":")] = int(p[1])
    avail_mb = round(mem.get("MemAvailable", 0) / 1024)
    add("可用内存", avail_mb >= 350, f"{avail_mb} MB 可用", "high")

    # 2) SnowLuma container memory
    try:
        out = subprocess.check_output(
            ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", "snowluma"],
            timeout=6, text=True,
        ).strip()
        used_str = out.split("/")[0].strip()
        used_gb = float(used_str.replace("GiB", "")) if "GiB" in used_str else (
            float(used_str.replace("MiB", "")) / 1024.0 if "MiB" in used_str else 0.0
        )
        add("SnowLuma 内存", used_gb < 2.2, f"{out}", "warn")
    except Exception as e:
        add("SnowLuma 内存", False, f"读取失败: {e}", "warn")

    # 3) OneBot online
    port = (s.get("napcat_http_port") or "3000").strip()
    tok = (s.get("napcat_http_token") or "").strip()
    ob_hdrs = {"Authorization": f"Bearer {tok}"} if tok else {}
    onebot_ok = False
    try:
        r = httpx.get(f"http://127.0.0.1:{port}/get_login_info", headers=ob_hdrs, timeout=5)
        d = (r.json().get("data") or {}) if r.status_code == 200 else {}
        onebot_ok = bool(d.get("user_id"))
        add("QQ 协议端", onebot_ok, f"{d.get('nickname','')} ({d.get('user_id','')})" if onebot_ok else f"HTTP {r.status_code}", "high")
    except Exception as e:
        add("QQ 协议端", False, str(e)[:80], "high")

    # 4) Main LLM
    with httpx.Client(timeout=20) as cli:
        for label, base_k, key_k, mdl_k in [
            ("主聊天模型", "llm_api_base", "llm_api_key", "llm_model"),
            ("考据备用模型", "llm_api_base", "llm_api_key", "huimou_model"),
        ]:
            base = (s.get(base_k) or "").strip().rstrip("/")
            key = (s.get(key_k) or "").strip()
            mdl = (s.get(mdl_k) or "").strip()
            if not base or not key or not mdl:
                add(label, False, "配置缺失", "warn")
                continue
            t0 = time.monotonic()
            try:
                r = cli.post(
                    f"{base}/chat/completions",
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json={"model": mdl, "messages": [{"role": "user", "content": "OK"}], "max_tokens": 8},
                )
                ms = int((time.monotonic() - t0) * 1000)
                ok = r.status_code == 200
                add(label, ok, f"{mdl} · HTTP {r.status_code} ({ms}ms)" if ok else f"{mdl} · HTTP {r.status_code}: {r.text[:80]}", "high")
            except Exception as e:
                add(label, False, f"{mdl} · {type(e).__name__}", "high")

    report = {
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "ok": len(alerts) == 0,
        "alerts": alerts,
        "checks": checks,
    }
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    if notify and alerts and onebot_ok:
        msg = "⚠️ 机器人健康巡检告警：\n" + "\n".join(alerts)
        try:
            httpx.post(
                f"http://127.0.0.1:{port}/send_private_msg",
                headers=ob_hdrs,
                json={"user_id": int(ALERT_QQ), "message": msg},
                timeout=8,
            )
        except Exception:
            pass

    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--notify", action="store_true")
    args = ap.parse_args()
    rep = run_check(notify=args.notify)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
