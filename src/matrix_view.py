#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""matrix_view.py —— v7 转发矩阵可视化（tkinter Canvas，纯标准库）

把「来源 × 通道」的绑定关系画成 N 行 × M 列网格：
    ●  已绑定且为激活主源
    ◐  已绑定备源 / 未激活
    ○  未绑定
    ▣  监视中（右键单元格打开/关闭，格内显示实时画面）
只取 ui_theme 里的颜色/字体常量，不自造配色。带：
    · 行列标题、图例、hover 高亮与 tooltip、左键点击回调
    · 右键打开/关闭监视回调、格内预览帧与无画面提示
    · 空态 / 加载中 / 错误 状态覆盖
    · 行列数变化自适应单元格大小，双向滚动条（至少 6 来源 × 8 通道不遮挡）

数据来自契约第 3 节 getRouteMatrix / 第 4 节 srv.matrix.matrix()：
    {"sources":[...], "channels":[...], "edges":[...], "outputs":[...]}
对字段命名做了多形态兼容（core-engine 未完成前也能安全渲染）。
"""
import tkinter as tk
from tkinter import ttk

import ui_theme as th

# 单元格符号
SYM_ACTIVE = "●"    # 激活主源
SYM_BACKUP = "◐"    # 备源
SYM_NONE = "○"      # 未绑定
SYM_MONITOR = "▣"   # 监视中


class MatrixView(tk.Frame):
    """来源 × 通道 绑定矩阵。

    用法：
        mv = MatrixView(parent, on_cell_click=cb, on_cell_right_click=cb2)
        mv.pack(fill="both", expand=True)   # 本身即 tk.Frame，也可用 mv.widget()
        mv.set_data(matrix_dict)
        mv.set_status("加载中…", "loading") / mv.clear_status()
    左键回调签名：on_cell_click(src_id, channel_key, current_role)
        current_role ∈ {"primary", "backup", "none"}
    右键回调签名：on_cell_right_click(src_id, channel_key, enable)
        enable=True 打开监视，False 关闭监视；不传则右键菜单不生效
    监视状态：set_monitored((src_id, channel_key), True/False)
              set_frame((src_id, channel_key), tk.PhotoImage | None)
              set_monitor_msg((src_id, channel_key), "提示文本")
    """

    ROW_HEAD_W = 168       # 左侧来源标题列宽
    COL_HEAD_H = 48        # 顶部通道标题行高
    CELL_MIN_W = 92
    CELL_MIN_H = 46
    CELL_MAX_W = 210
    CELL_MAX_H = 66
    PAD = 12

    def __init__(self, parent, on_cell_click=None, theme=None,
                 on_cell_right_click=None, **kw):
        self.th = theme or th
        kw.setdefault("bg", self.th.BG_CARD)
        tk.Frame.__init__(self, parent, **kw)
        self.on_cell_click = on_cell_click
        self.on_cell_right_click = on_cell_right_click
        self.data = {}
        self.sources = []       # 归一化 list[dict]
        self.channels = []      # 归一化 list[dict]
        self.edges = []         # 归一化 list[dict]
        self._hover = None      # (ri, ci)
        self._selected = None   # (ri, ci)
        self._status = None     # (text, kind)
        self._cfg_after = None
        self._menu = None       # 右键菜单引用，防止 GC
        self._monitored = set() # {(src_id, channel_key)}
        self._frames = {}       # {(src_id, channel_key): PhotoImage}
        self._monitor_msgs = {} # {(src_id, channel_key): 文本}
        self._build()

    def widget(self):
        """返回可直接 pack 的根容器（兼容两种调用习惯）。"""
        return self

    # ---------------------------------------------------------------- 构建
    def _build(self):
        t = self.th
        # 图例 / 说明条
        legend = tk.Frame(self, bg=t.BG_CARD)
        legend.pack(fill="x", padx=8, pady=(8, 2))
        tk.Label(legend, text="转发矩阵 · 来源(行) × 通道(列)",
                 bg=t.BG_CARD, fg=t.FG, font=t.UI_FONT_B).pack(side="left", padx=(2, 14))
        for sym, label, color in (
            (SYM_ACTIVE, "激活主源", t.GREEN),
            (SYM_BACKUP, "备源", t.AMBER),
            (SYM_NONE, "未绑定", t.FG_MUTED),
            (SYM_MONITOR, "监视中", t.CYAN),
        ):
            tk.Label(legend, text="%s %s" % (sym, label), bg=t.BG_CARD,
                     fg=color, font=t.UI_FONT).pack(side="left", padx=6)
        tk.Label(legend, text="左键：绑定/解绑   ·   右键：打开/关闭监视",
                 bg=t.BG_CARD, fg=t.FG_MUTED, font=t.UI_FONT).pack(side="right", padx=6)

        # 悬停信息条（hover tooltip 的文本镜像，最稳的可见反馈）
        self.hint = tk.Label(self, text="提示：左键切换绑定，右键单元格打开/关闭实时画面监视",
                             bg=t.BG_ELEV, fg=t.FG_MUTED, font=t.UI_FONT,
                             anchor="w", padx=10, pady=5)
        self.hint.pack(fill="x", padx=8, pady=(2, 6))

        # 绘图区：Canvas + 双向滚动条
        area = tk.Frame(self, bg=t.BG_CARD)
        area.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        area.columnconfigure(0, weight=1)
        area.rowconfigure(0, weight=1)

        self.canvas = tk.Canvas(area, bg=t.BG, highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")

        vb = ttk.Scrollbar(area, orient="vertical", command=self.canvas.yview)
        vb.grid(row=0, column=1, sticky="ns")
        hb = ttk.Scrollbar(area, orient="horizontal", command=self.canvas.xview)
        hb.grid(row=1, column=0, sticky="ew")
        self.canvas.configure(xscrollcommand=hb.set, yscrollcommand=vb.set)

        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", self._on_leave)
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Button-3>", self._on_right_click)
        self.canvas.bind("<Configure>", self._on_configure)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Shift-MouseWheel>", self._on_wheel_h)

    # ---------------------------------------------------------------- 数据归一化
    @staticmethod
    def _as_dict(x):
        if isinstance(x, dict):
            return x
        return {}

    @staticmethod
    def _g(d, *keys, **kw):
        """多字段名兼容取值。"""
        default = kw.get("default")
        for k in keys:
            if isinstance(d, dict) and k in d and d[k] not in (None, ""):
                return d[k]
        return default

    def _norm_sources(self, raw):
        out = []
        for i, s in enumerate(raw or []):
            if isinstance(s, dict):
                d = s
            else:
                d = {"id": str(s), "name": str(s)}
            sid = self._g(d, "id", "src_id", "source_id", "key", default="src_%d" % (i + 1))
            out.append({
                "id": str(sid),
                "name": str(self._g(d, "name", "label", "title", default=str(sid))),
                "type": str(self._g(d, "type", default="-")),
                "format": str(self._g(d, "format", default="-")),
                "health": str(self._g(d, "health", default="unknown")),
                "enabled": bool(self._g(d, "enabled", default=True)),
                "refs": self._g(d, "refs", default=[]) or [],
                "raw": d,
            })
        return out

    def _norm_channels(self, raw, raw_outputs):
        # 先建 outputs 索引，供 tooltip 显示
        outs_map = {}
        for o in (raw_outputs or []):
            if isinstance(o, dict):
                key = self._g(o, "channel", "channel_key", "key", default="")
                if key:
                    outs_map[str(key)] = o.get("outputs", o.get("list", []))
        out = []
        for i, c in enumerate(raw or []):
            if isinstance(c, dict):
                d = c
            else:
                d = {"key": str(c)}
            key = str(self._g(d, "key", "channel", "channel_key", "id", "name",
                              default="ch%d" % (i + 1)))
            out.append({
                "key": key,
                "name": str(self._g(d, "name", "title", default=key)),
                "active_source": self._g(d, "active_source", "active", default=None),
                "state": str(self._g(d, "state", "status", default="")),
                "outputs": outs_map.get(key, self._g(d, "outputs", default=[]) or []),
                "raw": d,
            })
        # outputs 里有但 channels 里没有的通道，补进来（数据更全）
        for k, ov in outs_map.items():
            if k not in [x["key"] for x in out]:
                out.append({"key": k, "name": k, "active_source": None,
                            "state": "", "outputs": ov, "raw": {}})
        return out

    def _norm_edges(self, raw):
        out = []
        for e in (raw or []):
            d = self._as_dict(e)
            if not d:
                continue
            src = str(self._g(d, "src", "src_id", "source", "source_id", default=""))
            ch = str(self._g(d, "channel", "channel_key", "ch", "key", default=""))
            if not src or not ch:
                continue
            out.append({
                "src": src,
                "channel": ch,
                "role": str(self._g(d, "role", default="primary")).lower(),
                "active": self._g(d, "active", "is_active", default=None),
                "raw": d,
            })
        return out

    def _normalize_activation(self):
        """补齐 active / active_source，兼容 core 未给全字段的情况。"""
        for ch in self.channels:
            if ch["active_source"] is None:
                for e in self.edges:
                    if e["channel"] == ch["key"] and e["role"] == "primary":
                        ch["active_source"] = e["src"]
                        break
        for e in self.edges:
            if e["active"] is None:
                ch = self._find_ch(e["channel"])
                e["active"] = bool(ch and ch.get("active_source") == e["src"]) or e["role"] == "primary"

    def _find_ch(self, key):
        for c in self.channels:
            if c["key"] == key:
                return c
        return None

    def _cell_geometry(self):
        """返回 (cell_w, cell_h, total_w, total_h)，render/_hit/取帧共用。"""
        w = self.canvas.winfo_width() or 980
        h = self.canvas.winfo_height() or 380
        n_r = max(1, len(self.sources))
        n_c = max(1, len(self.channels))
        avail_w = w - self.ROW_HEAD_W - self.PAD * 2
        avail_h = h - self.COL_HEAD_H - self.PAD * 2
        cell_w = max(self.CELL_MIN_W, min(self.CELL_MAX_W, avail_w / n_c))
        cell_h = max(self.CELL_MIN_H, min(self.CELL_MAX_H, avail_h / n_r))
        total_w = self.ROW_HEAD_W + len(self.channels) * cell_w + self.PAD * 2
        total_h = self.COL_HEAD_H + len(self.sources) * cell_h + self.PAD * 2
        return cell_w, cell_h, total_w, total_h

    def frame_size(self, src_id, channel_key):
        """返回该格子可用预览尺寸 (w, h)，供抓帧缩放使用。"""
        for ri, s in enumerate(self.sources):
            if s["id"] != str(src_id):
                continue
            for ci, c in enumerate(self.channels):
                if c["key"] != str(channel_key):
                    continue
                cw, ch, _, _ = self._cell_geometry()
                return max(48, int(cw) - 8), max(32, int(ch) - 8)
        return 160, 90

    # ---------------------------------------------------------------- 监视状态
    @staticmethod
    def _cell_key(src_id, channel_key):
        return (str(src_id), str(channel_key))

    def is_monitored(self, src_id, channel_key):
        return self._cell_key(src_id, channel_key) in self._monitored

    def set_monitored(self, src_id, channel_key, enabled):
        key = self._cell_key(src_id, channel_key)
        if enabled:
            self._monitored.add(key)
        else:
            self._monitored.discard(key)
            self._frames.pop(key, None)
            self._monitor_msgs.pop(key, None)
        self.render()

    def set_frame(self, src_id, channel_key, photo):
        """设置格内画面。photo=None 表示清画面。PhotoImage 引用由本组件持有。"""
        key = self._cell_key(src_id, channel_key)
        if photo is None:
            self._frames.pop(key, None)
        else:
            self._frames[key] = photo
        self._monitor_msgs.pop(key, None)
        self.render()

    def set_monitor_msg(self, src_id, channel_key, text):
        key = self._cell_key(src_id, channel_key)
        if text:
            self._monitor_msgs[key] = str(text)
        else:
            self._monitor_msgs.pop(key, None)
        self.render()

    def clear_monitors(self):
        self._monitored.clear()
        self._frames.clear()
        self._monitor_msgs.clear()
        self.render()

    def set_data(self, matrix_dict):
        """接收契约第 3 节 getRouteMatrix 结构并渲染。"""
        d = matrix_dict if isinstance(matrix_dict, dict) else {}
        self.data = d
        self.sources = self._norm_sources(d.get("sources"))
        self.channels = self._norm_channels(d.get("channels"), d.get("outputs"))
        self.edges = self._norm_edges(d.get("edges"))
        self._normalize_activation()
        # 行列变化后清掉失效的 hover / 选中
        n_r, n_c = len(self.sources), len(self.channels)
        if self._hover and (self._hover[0] >= n_r or self._hover[1] >= n_c):
            self._hover = None
        if self._selected and (self._selected[0] >= n_r or self._selected[1] >= n_c):
            self._selected = None
        self.render()

    def set_status(self, text, kind="info"):
        """友好状态覆盖：loading / empty / error / ok。"""
        self._status = (str(text), kind)
        self.render()

    def clear_status(self):
        self._status = None
        self.render()

    def get_selection(self):
        """返回当前选中单元格 (src_id, channel_key, role)，未选返回 None。"""
        if not self._selected:
            return None
        ri, ci = self._selected
        if ri >= len(self.sources) or ci >= len(self.channels):
            return None
        role, _ = self._cell_role(ri, ci)
        return (self.sources[ri]["id"], self.channels[ci]["key"], role)

    # ---------------------------------------------------------------- 单元格语义
    def _find_edge(self, src, ch):
        for e in self.edges:
            if e["src"] == src and e["channel"] == ch:
                return e
        return None

    def _cell_role(self, ri, ci):
        """返回 (role, label)。role ∈ primary/backup/none。"""
        src = self.sources[ri]
        ch = self.channels[ci]
        e = self._find_edge(src["id"], ch["key"])
        if e is None:
            return ("none", "○ 未绑定")
        if e.get("active"):
            return ("primary", "● 激活主源")
        return ("backup", "◐ 备源")

    # ---------------------------------------------------------------- 绘制
    def render(self):
        t = self.th
        c = self.canvas
        c.delete("all")
        w = c.winfo_width()
        h = c.winfo_height()
        if w <= 1:
            w = 980
        if h <= 1:
            h = 380
        c.configure(scrollregion=(0, 0, w, h))

        # 状态覆盖优先（加载中 / 错误 / 友好空态）
        if self._status:
            text, kind = self._status
            color = {"error": t.RED, "loading": t.CYAN, "ok": t.GREEN,
                     "empty": t.FG_MUTED}.get(kind, t.FG_MUTED)
            c.create_text(w / 2, h / 2 - 12, text=text, fill=color,
                          font=t.UI_FONT_B, justify="center")
            c.create_text(w / 2, h / 2 + 16,
                          text="（状态解除后自动显示矩阵）" if kind != "empty" else
                          "来源中心新增来源、通道控制添加通道后，这里会出现可点选的绑定网格",
                          fill=t.FG_MUTED, font=t.MONO_SM, justify="center")
            return

        # 空态：无来源或无通道
        if not self.sources or not self.channels:
            lines = ["转 发 矩 阵 空 态", ""]
            if not self.sources:
                lines.append("· 暂无来源：请到「来源中心」新增来源（test / 摄像头 / url …）")
            if not self.channels:
                lines.append("· 暂无通道：请到「通道控制」添加通道")
            lines += ["", "来源作为「行」、通道作为「列」，交叉点即为绑定关系"]
            c.create_text(w / 2, h / 2 - 10, text="\n".join(lines), fill=t.FG_MUTED,
                          font=t.UI_FONT, justify="center")
            return

        n_r, n_c = len(self.sources), len(self.channels)
        cell_w, cell_h, total_w, total_h = self._cell_geometry()
        c.configure(scrollregion=(0, 0, total_w, total_h))

        x0 = float(self.ROW_HEAD_W)
        y0 = float(self.COL_HEAD_H)

        # 左上角表头
        c.create_rectangle(0, 0, x0, y0, fill=t.BG_ELEV, outline=t.BORDER)
        c.create_text(x0 / 2, y0 / 2, text="来源 ＼ 通道", fill=t.CYAN, font=t.UI_FONT_B)

        # 列头（通道）
        for ci, ch in enumerate(self.channels):
            cx0 = x0 + ci * cell_w
            cx1 = cx0 + cell_w
            c.create_rectangle(cx0, 0, cx1, y0, fill=t.BG_ELEV, outline=t.BORDER)
            label = ch["name"]
            if len(label) > 18:
                label = label[:17] + "…"
            c.create_text((cx0 + cx1) / 2, y0 / 2 - 7, text=label,
                          fill=t.CYAN, font=t.MONO_SM)
            # 该通道激活源数
            act = sum(1 for e in self.edges if e["channel"] == ch["key"] and e.get("active"))
            c.create_text((cx0 + cx1) / 2, y0 / 2 + 11, text="主源 %d" % act,
                          fill=t.FG_MUTED, font=t.MONO_SM)

        # 行头（来源）+ 健康灯
        for ri, s in enumerate(self.sources):
            ry0 = y0 + ri * cell_h
            ry1 = ry0 + cell_h
            c.create_rectangle(0, ry0, x0, ry1, fill=t.BG_ELEV, outline=t.BORDER)
            # 运行灯
            if not s["enabled"]:
                lamp = t.FG_MUTED
            elif s["health"] == "online":
                lamp = t.GREEN
            elif s["health"] == "offline":
                lamp = t.RED
            else:
                lamp = t.AMBER
            c.create_oval(10, (ry0 + ry1) / 2 - 5, 20, (ry0 + ry1) / 2 + 5,
                          fill=lamp, outline="")
            name = s["name"]
            if len(name) > 16:
                name = name[:15] + "…"
            c.create_text(26, (ry0 + ry1) / 2 - 8, text=name, anchor="w",
                          fill=t.FG if s["enabled"] else t.FG_MUTED, font=t.UI_FONT)
            c.create_text(26, (ry0 + ry1) / 2 + 10,
                          text="%s/%s · 引用%d" % (s["type"], s["format"], len(s["refs"])),
                          anchor="w", fill=t.FG_MUTED, font=t.MONO_SM)

        # 单元格
        for ri in range(n_r):
            for ci in range(n_c):
                bx0 = x0 + ci * cell_w
                by0 = y0 + ri * cell_h
                bx1 = bx0 + cell_w
                by1 = by0 + cell_h
                s, ch = self.sources[ri], self.channels[ci]
                role, label = self._cell_role(ri, ci)
                sym = {"primary": SYM_ACTIVE, "backup": SYM_BACKUP, "none": SYM_NONE}[role]
                color = {"primary": t.GREEN, "backup": t.AMBER, "none": t.FG_MUTED}[role]

                hovered = self._hover == (ri, ci)
                selected = self._selected == (ri, ci)
                fill = t.BG_ELEV if hovered else (t.BG_CARD if (ri + ci) % 2 == 0 else t.BG)
                outline = t.CYAN if (hovered or selected) else t.BORDER
                width = 2 if (hovered or selected) else 1
                c.create_rectangle(bx0 + 2, by0 + 2, bx1 - 2, by1 - 2,
                                   fill=fill, outline=outline, width=width)

                mk = self._cell_key(s["id"], ch["key"])
                photo = self._frames.get(mk) if mk in self._monitored else None
                if photo is not None:
                    c.create_image((bx0 + bx1) / 2, (by0 + by1) / 2,
                                   image=photo, anchor="center")
                    c.create_rectangle(bx0 + 3, by0 + 3, bx1 - 3, by1 - 3,
                                       outline=t.CYAN, width=1)
                    c.create_text(bx0 + 8, by0 + 6, text=SYM_MONITOR + " 监视中",
                                  anchor="nw", fill=t.CYAN, font=t.MONO_SM)
                elif mk in self._monitored:
                    msg = self._monitor_msgs.get(mk, "正在取帧…")
                    c.create_text((bx0 + bx1) / 2, (by0 + by1) / 2 - 4,
                                  text=SYM_MONITOR, fill=t.CYAN,
                                  font=("Consolas", 18, "bold"))
                    c.create_text((bx0 + bx1) / 2, (by0 + by1) / 2 + 15,
                                  text=msg[:14], fill=t.AMBER, font=t.MONO_SM)
                else:
                    c.create_text((bx0 + bx1) / 2, (by0 + by1) / 2 - 4, text=sym,
                                  fill=color, font=("Consolas", 18, "bold"))
                    role_short = {"primary": "主源", "backup": "备源", "none": "—"}[role]
                    c.create_text((bx0 + bx1) / 2, (by0 + by1) / 2 + 15, text=role_short,
                                  fill=color, font=t.MONO_SM)

        # Canvas 浮层 tooltip（限制在可见区域内）
        if self._hover:
            self._draw_tooltip(c)

    def _draw_tooltip(self, c):
        t = self.th
        ri, ci = self._hover
        if ri >= len(self.sources) or ci >= len(self.channels):
            return
        s, ch = self.sources[ri], self.channels[ci]
        role, label = self._cell_role(ri, ci)
        next_act = {"none": "左键 → 绑定为主源",
                    "backup": "左键 → 设为主源 / 解绑",
                    "primary": "左键 → 切到备源 / 解绑"}[role]
        mon = "右键 → 关闭监视" if self.is_monitored(s["id"], ch["key"]) else "右键 → 打开监视"
        lines = [
            "来源：%s  [%s/%s]" % (s["name"], s["type"], s["format"]),
            "通道：%s" % ch["key"],
            "当前：%s   健康：%s" % (label, s["health"]),
            next_act,
            mon,
        ]
        text = "\n".join(lines)
        # 估算尺寸（等宽字近似）
        width = max(len(x) for x in lines) * 8 + 20
        height = len(lines) * 17 + 14
        # 可见区域原点
        vx0, vy0 = c.canvasx(0), c.canvasy(0)
        vw, vh = c.winfo_width(), c.winfo_height()
        px, py = vx0 + 16, vy0 + 16
        if px + width > vx0 + vw:
            px = vx0 + vw - width - 8
        if py + height > vy0 + vh:
            py = vy0 + vh - height - 8
        c.create_rectangle(px, py, px + width, py + height,
                           fill=t.BG_ELEV, outline=t.CYAN, width=1, tag="tip")
        c.create_text(px + 10, py + 8, text=text, anchor="nw", fill=t.FG,
                      font=t.MONO_SM, justify="left", tag="tip")

    # ---------------------------------------------------------------- 交互
    def _hit(self, event):
        x = self.canvas.canvasx(event.x)
        y = self.canvas.canvasy(event.y)
        if x < self.ROW_HEAD_W or y < self.COL_HEAD_H:
            return None
        if not self.sources or not self.channels:
            return None
        cell_w, cell_h, _, _ = self._cell_geometry()
        ci = int((x - self.ROW_HEAD_W) / cell_w)
        ri = int((y - self.COL_HEAD_H) / cell_h)
        if 0 <= ri < len(self.sources) and 0 <= ci < len(self.channels):
            return (ri, ci)
        return None

    def _hover_text(self, cell):
        t = self.th
        if not cell:
            return "提示：左键切换绑定，右键单元格打开/关闭实时画面监视"
        ri, ci = cell
        s, ch = self.sources[ri], self.channels[ci]
        role, label = self._cell_role(ri, ci)
        color_word = {"primary": "激活主源 ●", "backup": "备源 ◐", "none": "未绑定 ○"}[role]
        mon = "监视中 · 右键关闭" if self.is_monitored(s["id"], ch["key"]) else "右键打开监视"
        return "来源：%s   ·   通道：%s   ·   当前：%s   ·   健康：%s   ·   %s" % (
            s["name"], ch["key"], color_word, s["health"], mon)

    def _on_motion(self, event):
        cell = self._hit(event)
        if cell != self._hover:
            self._hover = cell
            self.hint.config(text=self._hover_text(cell),
                             fg=self.th.FG if cell else self.th.FG_MUTED)
            self.render()

    def _on_leave(self, event):
        self._hover = None
        self.hint.config(text=self._hover_text(None), fg=self.th.FG_MUTED)
        self.render()

    def _on_click(self, event):
        cell = self._hit(event)
        if not cell:
            return
        self._selected = cell
        ri, ci = cell
        role, _ = self._cell_role(ri, ci)
        self.render()
        if self.on_cell_click:
            try:
                self.on_cell_click(self.sources[ri]["id"],
                                   self.channels[ci]["key"], role)
            except Exception as e:
                # 回调异常不阻断 UI
                self.hint.config(text="[操作回调异常] " + str(e), fg=self.th.RED)

    def _build_cell_menu(self, src, ch, enabled):
        """构造单元格右键菜单；与弹窗动作分离，便于无鼠标事件测试。"""
        try:
            if self._menu is not None:
                self._menu.destroy()
        except Exception:
            pass
        menu = tk.Menu(self, tearoff=False, bg=self.th.BG_ELEV,
                       fg=self.th.FG, activebackground=self.th.BORDER,
                       activeforeground=self.th.FG)
        label = ("关闭监视 · %s" if enabled else "打开监视 · %s") % ch["key"]
        menu.add_command(
            label=label,
            command=lambda: self._invoke_monitor(src["id"], ch["key"], not enabled))
        return menu

    def _on_right_click(self, event):
        """右键单元格：打开/关闭监视，不影响左键绑定。"""
        if not self.on_cell_right_click:
            return
        cell = self._hit(event)
        if not cell:
            return
        ri, ci = cell
        src, ch = self.sources[ri], self.channels[ci]
        enabled = self.is_monitored(src["id"], ch["key"])
        self._menu = self._build_cell_menu(src, ch, enabled)
        try:
            self._menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._menu.grab_release()

    def _invoke_monitor(self, src_id, channel_key, enable):
        try:
            self.on_cell_right_click(src_id, channel_key, enable)
        except Exception as e:
            self.hint.config(text="[监视回调异常] %s" % e, fg=self.th.RED)

    def _on_configure(self, event):
        if self._cfg_after:
            try:
                self.after_cancel(self._cfg_after)
            except Exception:
                pass
        self._cfg_after = self.after(60, self._safe_render)

    def _safe_render(self):
        try:
            self.render()
        except Exception:
            pass

    def _on_wheel(self, event):
        try:
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except Exception:
            pass

    def _on_wheel_h(self, event):
        try:
            self.canvas.xview_scroll(int(-1 * (event.delta / 120)), "units")
        except Exception:
            pass


__all__ = ["MatrixView", "SYM_ACTIVE", "SYM_BACKUP", "SYM_NONE", "SYM_MONITOR"]
