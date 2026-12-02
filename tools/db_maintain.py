#!/usr/bin/env python3
"""每日轻量维护：
1. 清理 bot.db 中超过 90 天的旧 group_messages 并执行 PRAGMA optimize
2. 清理 SnowLuma QQ 客户端超过 3 天的 nt_data/log 与超过 14 天的旧图片/视频缓存（不触碰登录态与 nt_db）
"""
import glob
import os
import sqlite3
import time
from datetime import datetime, timedelta

DB_PATH = "/opt/qq-roleplay-bot/data/bot.db"
KEEP_DAYS = 90
QQ_VOL = "/var/lib/docker/volumes/qq-client-config/_data/QQ"


def prune_group_messages():
    if not os.path.isfile(DB_PATH):
        return
    cutoff = (datetime.now() - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA synchronous=NORMAL")
        cur = conn.execute("DELETE FROM group_messages WHERE created_at < ?", (cutoff,))
        deleted = cur.rowcount
        conn.execute("PRAGMA optimize")
        conn.commit()
        print(f"[{datetime.now():%F %T}] group_messages pruned (> {KEEP_DAYS}d, < {cutoff}): {deleted} rows")
    finally:
        conn.close()


def clean_qq_cache():
    if not os.path.isdir(QQ_VOL):
        return
    now = time.time()
    removed_files = 0
    freed_bytes = 0

    def _clean_dir(pattern: str, max_age_days: int):
        nonlocal removed_files, freed_bytes
        cutoff = now - max_age_days * 86400
        for d in glob.glob(pattern):
            if not os.path.isdir(d):
                continue
            for root, _, files in os.walk(d):
                for fn in files:
                    p = os.path.join(root, fn)
                    try:
                        st = os.lstat(p)
                        if st.st_mtime < cutoff:
                            os.remove(p)
                            removed_files += 1
                            freed_bytes += st.st_size
                    except Exception:
                        pass

    _clean_dir(os.path.join(QQ_VOL, "nt_qq_*", "nt_data", "log"), 3)
    _clean_dir(os.path.join(QQ_VOL, "nt_qq_*", "nt_data", "Pic"), 14)
    _clean_dir(os.path.join(QQ_VOL, "nt_qq_*", "nt_data", "Video"), 14)
    print(f"[{datetime.now():%F %T}] qq cache cleaned: {removed_files} files, {freed_bytes / (1024*1024):.1f} MB")


if __name__ == "__main__":
    prune_group_messages()
    clean_qq_cache()
