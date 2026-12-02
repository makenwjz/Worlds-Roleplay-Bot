# -*- coding: utf-8 -*-
"""液体喷溅头像的动图生成器。

输入一张头像图（bytes），输出一个 GIF：液体从顶部一点点喷溅下来，
在头像上留下星星点点的小液滴（不铺满，只作点缀）。
纯程序生成（numpy + Pillow），不依赖外部素材。
"""
import io
import numpy as np
from PIL import Image, ImageDraw


def make_liquid_splash(avatar_bytes: bytes, *, frames: int = 24, size: int = 512,
                       color: tuple = (40, 150, 230), seed: int = 42) -> bytes:
    """生成"从顶部喷溅、头像上星星点点液滴"的 GIF，返回 GIF bytes。"""
    avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGB").resize((size, size), Image.LANCZOS)
    arr = np.array(avatar).astype(np.float32)
    rng = np.random.default_rng(seed)

    base = tuple(int(x) for x in color)
    highlight = tuple(min(255, int(x * 1.55)) for x in base)  # 液滴高光（更亮）

    # 每个液滴：[x, y, r, vx, vy, stop_y]
    drops = []
    frames_out = []

    for i in range(frames):
        # 1) 更新已有液滴：下落（带重力），到达随机停留高度就停住
        alive = []
        for x, y, r, vx, vy, stop_y in drops:
            if y < stop_y:
                x += vx
                y += vy
                vy += 0.35  # 重力加速
            else:
                y = stop_y
            if y < size + 12 and -12 <= x <= size + 12:
                alive.append([x, y, r, vx, vy, stop_y])
        drops = alive

        # 2) 顶部喷溅源喷出新液滴（喷溅源在顶部中央附近，水平散开）
        n_new = int(rng.integers(4, 14))
        for _ in range(n_new):
            x = size * 0.5 + rng.uniform(-size * 0.35, size * 0.35)
            y = rng.uniform(-12, 4)
            r = rng.uniform(1.5, 3.2)          # 星星点点的小液滴
            vx = rng.uniform(-2.2, 2.2)        # 水平散开
            vy = rng.uniform(3, 11)            # 下落初速
            stop_y = rng.uniform(size * 0.2, size * 0.95)  # 随机停留高度（散布头像各处）
            drops.append([x, y, r, vx, vy, stop_y])

        # 3) 把液滴画到头像上
        img = Image.fromarray(arr.astype(np.uint8))
        draw = ImageDraw.Draw(img)
        for x, y, r, _vx, _vy, _stop in drops:
            xi, yi = int(x), int(y)
            if 0 <= yi < size and 0 <= xi < size:
                draw.ellipse([xi - r, yi - r, xi + r, yi + r], fill=base)
                # 高光小点（模拟液滴反光）
                draw.ellipse([xi - r * 0.35, yi - r * 0.5, xi + r * 0.35, yi + r * 0.1], fill=highlight)
        frames_out.append(img)

    buf = io.BytesIO()
    frames_out[0].save(
        buf, format="GIF", save_all=True, append_images=frames_out[1:],
        duration=80, loop=0, disposal=2,
    )
    return buf.getvalue()
