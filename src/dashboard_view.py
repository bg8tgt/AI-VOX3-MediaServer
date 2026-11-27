#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dashboard_view.py —— 科技风数据大屏（软件端主页）

参照“可视化大数据中心”大屏风格，用 tkinter Canvas 纯标准库绘制：
顶部大数字统计条 + 环形协议分布 + 三仪表盘 + 带宽柱状趋势 + 流注册表表格。
数据来自 zlm_server.MediaServer.dashboard()，与 WEB 管理端同源同权限。
"""
import math
import time
import tkinter as tk
from tkinter import ttk

import ui_theme as th

# v11：统一引用 ui_theme 的单一事实来源，保证大屏与控制台配色一致，
# 以后只需改 ui_theme 一处即可全局生效。保留个别大屏专属色（图表调色板）。
DARK = th.BG
PANEL = "#0a2340"
PANEL2 = "#0d2c50"
BORDER = th.BORDER
CYAN = th.CYAN
BLUE = th.BLUE
GREEN = th.GREEN
RED = th.RED
AMBER = th.AMBER
PURPLE = th.PURPLE
TXT = th.FG
MUTED = th.FG_MUTED
PALETTE = [CYAN, BLUE, GREEN, RED, AMBER, PURPLE, "#f472b6", "#38bdf8"]


def _panel(parent, title):
    f = tk.Frame(parent, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
    tk.Label(f, text="◈ " + title, bg=PANEL, fg=CYAN,
             font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w", padx=10, pady=(7, 2))
    return f


class DashboardView:
    def __init__(self, parent, srv):
        self.srv = srv
        self.root = tk.Frame(parent, bg=DARK)
        self.data = None
        self._build()

    def widget(self):
        return self.root

    def _build(self):
        # 标题
        bar = tk.Frame(self.root, bg="#0a2b52", height=44)
        bar.pack(fill="x", padx=6, pady=(6, 4))
        bar.pack_propagate(False)
        tk.Label(bar, text="可 视 化 大 数 据 中 心", bg="#0a2b52", fg="#eaf7ff",
                 font=("Microsoft YaHei UI", 17, "bold")).pack(expand=True)
        self.lbl_clock = tk.Label(self.root, bg=DARK, fg=MUTED, font=("Consolas", 9))
        self.lbl_clock.pack(anchor="e", padx=12)

        # 顶部统计数字条
        stat = tk.Frame(self.root, bg=PANEL2, highlightbackground=BORDER, highlightthickness=1)
        stat.pack(fill="x", padx=6, pady=4)
        self.kpi = {}
        specs = [("streams_total", "通道总数", RED), ("streams_running", "运行中", CYAN),
                 ("readers", "在线观众", GREEN), ("bytes_speed", "实时带宽 KB/s", RED),
                 ("hooks", "WebHook 事件", CYAN), ("uptime", "运行时长", GREEN)]
        for i, (key, label, color) in enumerate(specs):
            cell = tk.Frame(stat, bg=PANEL2)
            cell.pack(side="left", expand=True, fill="y", padx=6, pady=8)
            v = tk.Label(cell, text="0", bg=PANEL2, fg=color, font=("Consolas", 20, "bold"))
            v.pack()
            tk.Label(cell, text=label, bg=PANEL2, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack()
            self.kpi[key] = v

        # 中部三栏
        mid = tk.Frame(self.root, bg=DARK)
        mid.pack(fill="x", padx=6, pady=4)
        left = _panel(mid, "协议分布")
        left.pack(side="left", fill="both", expand=True, padx=(0, 4))
        self.c_protocol = tk.Canvas(left, width=250, height=200, bg=DARK, highlightthickness=0)
        self.c_protocol.pack(padx=6, pady=4)

        center = _panel(mid, "关键指标仪表")
        center.pack(side="left", fill="both", expand=True, padx=4)
        gc = tk.Frame(center, bg=PANEL)
        gc.pack(expand=True)
        self.gauges = []
        for name, color in [("通道利用率", CYAN), ("在线负载", GREEN), ("事件负载", AMBER)]:
            c = tk.Canvas(gc, width=150, height=150, bg=PANEL, highlightthickness=0)
            c.pack(side="left", padx=6, pady=6)
            self.gauges.append((c, name, color))

        right = _panel(mid, "输入源占比")
        right.pack(side="left", fill="both", expand=True, padx=(4, 0))
        self.c_source = tk.Canvas(right, width=250, height=200, bg=DARK, highlightthickness=0)
        self.c_source.pack(padx=6, pady=4)

        # 带宽趋势
        trend = _panel(self.root, "带宽趋势 (KB/s)")
        trend.pack(fill="x", padx=6, pady=4)
        self.c_trend = tk.Canvas(trend, width=900, height=150, bg=DARK, highlightthickness=0)
        self.c_trend.pack(fill="x", padx=6, pady=4)

        # 流表格
        tblp = _panel(self.root, "流注册表 · 通道明细（与 WEB 端同源）")
        tblp.pack(fill="both", expand=True, padx=6, pady=(4, 8))
        cols = ("state", "key", "source", "res", "fps", "speed", "readers", "alive")
        self.tree = ttk.Treeview(tblp, columns=cols, show="headings", height=8)
        heads = {"state": "状态", "key": "app/stream", "source": "输入源", "res": "分辨率",
                 "fps": "帧率", "speed": "速率", "readers": "观众", "alive": "存活"}
        widths = {"state": 70, "key": 170, "source": 130, "res": 100,
                  "fps": 60, "speed": 90, "readers": 70, "alive": 70}
        for c in cols:
            self.tree.heading(c, text=heads[c])
            self.tree.column(c, width=widths[c], anchor="center")
        self.tree.pack(fill="both", expand=True, padx=6, pady=4)

    # ---------------------------------------------------------------- 绘制
    def refresh(self, data):
        self.data = data
        self.lbl_clock.config(text="当前日期: " + time.strftime("%Y-%m-%d %H:%M:%S"))
        for key, w in self.kpi.items():
            v = data.get(key, 0)
            if key == "bytes_speed":
                w.config(text="%.0f" % (v / 1024.0))
            elif key == "uptime":
                w.config(text=("%dm" % (v // 60)) if v < 3600 else ("%dh" % (v // 3600)))
            else:
                w.config(text=str(v))
        self._draw_donut(self.c_protocol, data.get("protocols", []), "协议分布")
        self._draw_donut(self.c_source, data.get("sources", []), "输入源")
        self._draw_gauges(data)
        self._draw_trend(data.get("history", []))
        self._fill_table(data.get("streams", []))

    def _draw_donut(self, c, pairs, title):
        c.delete("all")
        pairs = [(k, v) for k, v in pairs if v and v > 0]
        total = sum(v for _, v in pairs) or 1
        cx, cy, r = 118, 96, 62
        start = 90
        for i, (k, v) in enumerate(pairs):
            ext = 360.0 * v / total
            color = PALETTE[i % len(PALETTE)]
            c.create_arc(cx - r, cy - r, cx + r, cy + r, start=start, extent=ext,
                         fill=color, outline=DARK, width=2)
            start += ext
        c.create_oval(cx - 34, cy - 34, cx + 34, cy + 34, fill=DARK, outline=BORDER)
        c.create_text(cx, cy, text=str(total), fill=TXT, font=("Consolas", 16, "bold"))
        # 图例
        ly = 24
        for i, (k, v) in enumerate(pairs[:6]):
            color = PALETTE[i % len(PALETTE)]
            c.create_rectangle(200, ly, 210, ly + 8, fill=color, outline="")
            c.create_text(214, ly + 4, text="%s %d" % (k, v), fill=MUTED,
                          font=("Microsoft YaHei UI", 9), anchor="w")
            ly += 20

    def _draw_gauges(self, data):
        total = data.get("streams_total", 0) or 1
        vals = [data.get("streams_running", 0) / total,
                min(1.0, data.get("readers", 0) / 20.0),
                min(1.0, data.get("hooks", 0) / 100.0)]
        labels = [str(data.get("streams_running", 0)) + "/" + str(data.get("streams_total", 0)),
                  str(data.get("readers", 0)), str(data.get("hooks", 0))]
        for (c, name, color), pct, lab in zip(self.gauges, vals, labels):
            c.delete("all")
            cx, cy, r = 75, 82, 58
            c.create_arc(cx - r, cy - r, cx + r, cy + r, start=0, extent=180,
                         style="arc", outline="#123a5c", width=11)
            c.create_arc(cx - r, cy - r, cx + r, cy + r, start=0, extent=180 * max(0, min(1, pct)),
                         style="arc", outline=color, width=11)
            a = math.pi - math.pi * max(0, min(1, pct))
            c.create_line(cx, cy, cx + r * 0.75 * math.cos(a), cy - r * 0.75 * math.sin(a),
                          fill="#9fd8ff", width=2)
            c.create_text(cx, cy - 18, text=lab, fill="#eaf7ff", font=("Consolas", 16, "bold"))
            c.create_text(cx, cy + 14, text=name, fill=MUTED, font=("Microsoft YaHei UI", 9))

    def _draw_trend(self, history):
        c = self.c_trend
        c.delete("all")
        w = c.winfo_width() or 900
        h = 150
        vals = [(t, v / 1024.0) for t, v in history[-60:]]
        if not vals:
            c.create_text(w / 2, h / 2, text="采集中…", fill=MUTED, font=("Consolas", 11))
            return
        mx = max(v for _, v in vals) or 1
        n = len(vals)
        bw = max(2, (w - 40) / n * 0.6)
        for i, (t, v) in enumerate(vals):
            x = 20 + (w - 40) * i / max(1, n - 1)
            bh = (h - 40) * v / mx
            c.create_rectangle(x - bw / 2, h - 24 - bh, x + bw / 2, h - 24,
                               fill=CYAN, outline="")
        c.create_text(8, 12, text="%.0f" % mx, fill=MUTED, font=("Consolas", 9), anchor="w")
        c.create_text(8, h - 26, text="0", fill=MUTED, font=("Consolas", 9), anchor="w")

    def _fill_table(self, streams):
        self.tree.delete(*self.tree.get_children())
        for s in streams:
            self.tree.insert("", "end", values=(
                ("● 运行" if s.get("running") else "○ 停止"),
                s.get("key", ""), s.get("source", ""), s.get("resolution", ""),
                s.get("fps", 0), "%.1fK" % (s.get("speed", 0) / 1024.0),
                s.get("readers", 0), "%ds" % s.get("alive", 0)))
