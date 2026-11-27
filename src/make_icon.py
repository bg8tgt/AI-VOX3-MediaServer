#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""make_icon.py —— 纯标准库生成科技风 app.ico（无 Pillow 依赖）。

图案：深蓝底 + 青色同心圆弧（组播波纹）+ 中心声波柱，象征"音频向外广播"。
输出：app.ico（含 16/32/48/64/128/256 多尺寸 PNG 帧）。
"""
import math
import os
import struct
import zlib


def make_png(size):
    """画一个 size x size 的 RGBA 图标，返回 PNG bytes。"""
    S = size
    ss = 3 if S <= 64 else 2          # 超采样抗锯齿
    W = S * ss
    # 背景色（深蓝紫）与前景（青蓝）
    bg = (12, 18, 38, 255)
    px = [[bg for _ in range(W)] for _ in range(W)]

    cx = cy = W / 2.0

    def inside_round_rect(x, y, half, r):
        ax, ay = abs(x - cx), abs(y - cy)
        if ax > half - r or ay > half - r:
            return (ax - (half - r)) ** 2 + (ay - (half - r)) ** 2 <= r * r
        return ax <= half and ay <= half

    half = W * 0.47
    rad = W * 0.20

    def blend(x, y, color, alpha=1.0):
        if 0 <= x < W and 0 <= y < W:
            r0, g0, b0, a0 = px[y][x]
            px[y][x] = (int(r0 * (1 - alpha) + color[0] * alpha),
                        int(g0 * (1 - alpha) + color[1] * alpha),
                        int(b0 * (1 - alpha) + color[2] * alpha),
                        255)

    # 圆角底：边缘稍亮的渐变
    for y in range(W):
        for x in range(W):
            if not inside_round_rect(x + 0.5, y + 0.5, half, rad):
                px[y][x] = (0, 0, 0, 0)
            else:
                # 对角渐变：左上偏亮
                t = (x + y) / (2.0 * W)
                blend(x, y, (int(18 + 10 * t), int(32 + 18 * t), int(64 + 30 * t), 255))

    cyan = (56, 224, 232)
    blue = (96, 165, 250)

    # 同心圆弧（3 圈），越外越淡：象征组播波纹
    for ring, (rr, width, col, al) in enumerate([
        (0.18, 0.030, cyan, 1.0),
        (0.30, 0.026, blue, 0.85),
        (0.42, 0.022, cyan, 0.55),
    ]):
        r = W * rr
        for y in range(W):
            for x in range(W):
                dx, dy = x + 0.5 - cx, y + 0.5 - cy
                d = math.hypot(dx, dy)
                if abs(d - r) < W * width / 2:
                    # 只画上方 270°，留一个开口（声波向外）
                    ang = math.degrees(math.atan2(dy, dx))
                    blend(x, y, col, al)

    # 中心声波柱（5 根竖条，中间高）
    bars = [(-0.10, 0.10), (-0.05, 0.20), (0.0, 0.30), (0.05, 0.20), (0.10, 0.10)]
    bw = W * 0.035
    for bx, bh in bars:
        x0 = int(cx + bx * W - bw / 2)
        x1 = int(cx + bx * W + bw / 2)
        y0 = int(cy - bh * W / 2)
        y1 = int(cy + bh * W / 2)
        for y in range(y0, y1):
            for x in range(x0, x1):
                blend(x, y, (125, 249, 255), 1.0)

    # 降采样
    out = []
    for y in range(S):
        row = []
        for x in range(S):
            rs = gs = bs = as_ = 0
            for dy in range(ss):
                for dx in range(ss):
                    r, g, b, a = px[y * ss + dy][x * ss + dx]
                    rs += r * a; gs += g * a; bs += b * a; as_ += a
            if as_ == 0:
                row.append((0, 0, 0, 0))
            else:
                row.append((rs // as_, gs // as_, bs // as_, as_ // (ss * ss)))
        out.append(row)

    # 写 PNG：RGBA，每行前加 filter byte 0
    raw = bytearray()
    for row in out:
        raw.append(0)
        for r, g, b, a in row:
            raw += bytes((r, g, b, a))

    def chunk(tag, data):
        c = struct.pack("!I", len(data)) + tag + data
        c += struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        return c

    ihdr = struct.pack("!IIBBBBB", S, S, 8, 6, 0, 0, 0)  # 8bit RGBA
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + chunk(b"IEND", b""))


def make_ico(sizes, path):
    """把多个尺寸的 PNG 打进一个 ICO 文件。"""
    frames = [(s, make_png(s)) for s in sizes]
    n = len(frames)
    header = struct.pack("<HHH", 0, 1, n)
    offset = 6 + 16 * n
    entries = bytearray()
    data = bytearray()
    for s, png in frames:
        w = 0 if s >= 256 else s
        h = 0 if s >= 256 else s
        entries += struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
        data += png
    with open(path, "wb") as f:
        f.write(header + bytes(entries) + bytes(data))
    return path


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    ico = os.path.join(here, "app.ico")
    make_ico([16, 32, 48, 64, 128, 256], ico)
    print("生成", ico, os.path.getsize(ico), "bytes")
