#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ui_theme.py —— 深色科技风 tkinter 主题（纯标准库，三个程序共用）

配色：午夜蓝底 + 青蓝霓虹强调 + 等宽数据字，状态灯/分组卡片/顶部标题栏。
只依赖 tkinter.ttk，不引入任何第三方库。
"""
import os
import sys
import tkinter as tk
from tkinter import ttk

# ---------------------------------------------------------------- 配色
# v11 科技感升级：在 v10 午夜蓝+青霓虹的基础上强化层次与辉光，保持高对比度。
# 这是桌面端所有程序共用的"单一事实来源"——改这里的色值可全局生效。
BG          = "#070b16"   # 主背景（深空蓝，比原版更深，突出霓虹元素）
BG_CARD     = "#0f1728"   # 卡片背景
BG_ELEV     = "#1b2740"   # 抬起元素（输入框/下拉底）
BORDER      = "#21406b"   # 边框（略提亮，卡片轮廓更清晰）
FG          = "#e6f0fa"   # 主文字（冷白，略提亮）
FG_MUTED    = "#8fa8c4"   # 次文字
CYAN        = "#3ddcff"   # 霓虹青（主强调色，更亮）
BLUE        = "#5b9dff"   # 蓝
PURPLE      = "#a78bfa"   # 赛博紫（新增，用于分类/图表第 7 色）
GREEN       = "#4ade80"   # 绿（正常）
AMBER       = "#fbbf24"   # 琥珀（警告）
RED         = "#fb7185"   # 红（异常，偏霓虹）
ACCENT_BG   = "#0b6e8a"   # 强调按钮底（青，比原 0e7490 更饱和）
ACCENT_BG2  = "#0891b2"   # 强调按钮 hover
ACCENT_FG   = "#eafaff"   # 强调按钮上的高亮文字（冷白泛青）
MONO        = ("Consolas", 10)
MONO_SM     = ("Consolas", 9)
UI_FONT     = ("Microsoft YaHei UI", 10)
UI_FONT_B   = ("Microsoft YaHei UI", 11, "bold")
TITLE_FONT  = ("Microsoft YaHei UI", 16, "bold")

def _find_icon():
    """源码目录 或 PyInstaller onefile 解包目录。"""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    p = os.path.join(base, "app.ico")
    if os.path.exists(p):
        return p
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.ico")


APP_ICO = _find_icon()


def setup(root, title, subtitle="", size="640x600", minsize=None):
    """配置窗口：深色背景、标题栏、ttk 主题。返回 (header_frame, content_frame)。"""
    root.title(title)
    root.geometry(size)
    if minsize:
        root.minsize(*minsize)
    root.configure(bg=BG)
    try:
        root.iconbitmap(APP_ICO)
    except Exception:
        pass
    # v7.5：主窗口必须完全不透明。之前的 0.97 会让后面窗口的文字透出来，
    # 叠加在深色内容区上导致表格/按钮文字发灰、看起来像「功能丢失」。
    try:
        root.attributes("-alpha", 1.0)
    except Exception:
        pass

    # ttk 主题用 clam 做底（可改色），其它主题不改控件底色
    style = ttk.Style()
    try:
        style.theme_use("clam")
    except Exception:
        pass
    style.configure(".", background=BG, foreground=FG, fieldbackground=BG_ELEV,
                    bordercolor=BORDER, font=UI_FONT)
    style.configure("TFrame", background=BG)
    style.configure("Card.TLabelframe", background=BG_CARD, bordercolor=BORDER,
                    relief="groove")
    style.configure("Card.TLabelframe.Label", background=BG_CARD, foreground=CYAN,
                    font=UI_FONT_B)
    style.configure("TLabel", background=BG, foreground=FG, font=UI_FONT)
    style.configure("Card.TLabel", background=BG_CARD, foreground=FG, font=UI_FONT)
    style.configure("Muted.TLabel", background=BG, foreground=FG_MUTED, font=UI_FONT)
    style.configure("MutedCard.TLabel", background=BG_CARD, foreground=FG_MUTED, font=UI_FONT)
    style.configure("TEntry", fieldbackground=BG_ELEV, foreground=FG,
                    insertcolor=CYAN, bordercolor=BORDER, relief="flat")
    style.configure("TCombobox", fieldbackground=BG_ELEV, foreground=FG,
                    arrowcolor=CYAN, bordercolor=BORDER)
    # v7.3：readonly/disabled 状态下 clam 会把 fieldbackground 重置为系统白底，
    # 必须在 map 中显式覆盖，否则「来源池 / app / stream」等只读框白底浅字看不清。
    style.map("TEntry",
              fieldbackground=[("readonly", BG_ELEV), ("disabled", BG_ELEV),
                               ("active", BG_ELEV), ("focus", BG_ELEV)],
              foreground=[("readonly", FG), ("disabled", FG_MUTED)])
    style.map("TCombobox",
              fieldbackground=[("readonly", BG_ELEV), ("disabled", BG_ELEV),
                               ("active", BG_ELEV), ("focus", BG_ELEV)],
              foreground=[("readonly", FG), ("disabled", FG_MUTED)])
    # v7.4：合并页使用 Notebook，显式深色选项卡（clam 默认浅色标签底）
    style.configure("TNotebook", background=BG, bordercolor=BORDER, tabmargins=(2, 4, 2, 0))
    style.configure("TNotebook.Tab", background=BG_ELEV, foreground=FG_MUTED,
                    bordercolor=BORDER, padding=(14, 6), font=UI_FONT)
    style.map("TNotebook.Tab",
              background=[("selected", ACCENT_BG), ("active", BORDER)],
              foreground=[("selected", ACCENT_FG), ("active", FG)])
    style.configure("TRadiobutton", background=BG, foreground=FG, indicatorcolor=BG_ELEV)
    style.map("TRadiobutton", background=[("selected", BG_CARD)],
              foreground=[("selected", CYAN)])
    style.configure("TCheckbutton", background=BG_CARD, foreground=FG, indicatorcolor=BG_ELEV)
    style.map("TCheckbutton", background=[("selected", BG_CARD)],
              foreground=[("selected", CYAN)])
    style.configure("TButton", background=BG_ELEV, foreground=FG, bordercolor=BORDER,
                    relief="flat", font=UI_FONT, padding=(10, 6))
    # v7.2：显式覆盖所有交互态前景，避免部分按钮文字偏暗看不清。
    style.map("TButton",
              background=[("active", BORDER), ("pressed", ACCENT_BG), ("disabled", BG_ELEV)],
              foreground=[("active", FG), ("pressed", ACCENT_FG), ("disabled", "#64748b")])
    style.configure("Accent.TButton", background=ACCENT_BG, foreground=ACCENT_FG,
                    bordercolor=CYAN, relief="flat", font=UI_FONT_B, padding=(12, 7))
    style.map("Accent.TButton",
              background=[("active", ACCENT_BG2), ("pressed", "#155e75"), ("disabled", BG_ELEV)],
              foreground=[("active", ACCENT_FG), ("pressed", "#ffffff"), ("disabled", "#64748b")])
    style.configure("Danger.TButton", background="#7f1d1d", foreground="#fef2f2",
                    bordercolor=RED, relief="flat", font=UI_FONT, padding=(10, 6))
    style.map("Danger.TButton",
              background=[("active", "#991b1b"), ("pressed", "#b91c1c"), ("disabled", BG_ELEV)],
              foreground=[("active", "#fef2f2"), ("pressed", "#ffffff"), ("disabled", "#64748b")])
    style.configure("TScale", background=BG_CARD, troughcolor=BG_ELEV, slidercolor=CYAN)

    # ---- v7.1：Treeview 深度深色定制 ----
    # clam 主题下 Treeview 的行/表头默认白底，浅色状态字(run=绿/off=灰)会看不清。
    # 这里统一显式指定底色与前景，并覆盖 hover / selected 等所有交互态，彻底消除白底。
    style.configure("Treeview",
                    background=BG_CARD, fieldbackground=BG_CARD, foreground=FG,
                    bordercolor=BORDER, lightcolor=BG_CARD, darkcolor=BG_CARD,
                    rowheight=26, font=UI_FONT)
    style.map("Treeview",
              background=[("selected", ACCENT_BG), ("disabled", BG_ELEV)],
              foreground=[("selected", ACCENT_FG), ("disabled", FG_MUTED)])
    style.configure("Treeview.Heading",
                    background=BG_ELEV, foreground=CYAN, bordercolor=BORDER,
                    lightcolor=BG_ELEV, darkcolor=BG_ELEV, relief="flat", font=UI_FONT_B)
    style.map("Treeview.Heading", background=[("active", BORDER), ("pressed", ACCENT_BG)],
              foreground=[("active", FG)])
    # 滚动条 / Combobox 下拉列表（clam 下也可能露白）
    style.configure("Vertical.TScrollbar", background=BG_ELEV, troughcolor=BG_CARD,
                    bordercolor=BORDER, arrowcolor=CYAN, darkcolor=BG_CARD, lightcolor=BG_CARD)
    style.configure("Horizontal.TScrollbar", background=BG_ELEV, troughcolor=BG_CARD,
                    bordercolor=BORDER, arrowcolor=CYAN, darkcolor=BG_CARD, lightcolor=BG_CARD)
    # ---- v7.2：Combobox 下拉列表白底浅字的彻底修复 ----
    # 根因： clam 主题下 Combobox 的弹出列表是独立 Listbox，默认白底黑字；
    # 之前用默认 priority="interactive" 会被控件内建默认值覆盖，部分项仍露白。
    # 修复：用 priority="user"（option 数据库最高优先级），并加全局 Listbox 兜底。
    try:
        P = "user"  # 关键：高于 interactive/widgetDefault，确保覆盖默认值
        for pattern, value in (
            # v7.3：原生 tk.Entry 的 readonly/disabled 有独立背景选项，默认白底。
            # 全局兜底，覆盖 console_v7 里所有 readonly=True 的 app/stream 输入框。
            ("*Entry.readonlybackground", BG_ELEV),
            ("*Entry.disabledbackground", BG_ELEV),
            ("*Entry.background", BG_ELEV),
            ("*Entry.foreground", FG),
            ("*Entry.insertbackground", CYAN),
            ("*TCombobox*Listbox.background", BG_ELEV),
            ("*TCombobox*Listbox.foreground", FG),
            ("*TCombobox*Listbox.selectBackground", ACCENT_BG),
            ("*TCombobox*Listbox.selectForeground", ACCENT_FG),
            ("*TCombobox*Listbox.font", UI_FONT),
            ("*TCombobox*Listbox.activeBackground", ACCENT_BG),
            ("*TCombobox*Listbox.relief", "flat"),
            # 全局兜底：弹窗列表在某些 Tk 版本上不走 TCombobox 路径
            ("*Listbox.background", BG_ELEV),
            ("*Listbox.foreground", FG),
            ("*Listbox.selectBackground", ACCENT_BG),
            ("*Listbox.selectForeground", ACCENT_FG),
        ):
            root.option_add(pattern, value, P)
        # Combobox 弹窗外框（Popdown）也强制深色，消除白边
        style.configure("ComboboxPopdownFrame", background=BG_ELEV, bordercolor=BORDER,
                        relief="flat")
    except Exception:
        pass

    # ---- 顶部标题栏 ----
    header = tk.Frame(root, bg=BG, height=64)
    header.pack(fill="x", padx=14, pady=(12, 4))
    header.pack_propagate(False)
    # 左侧青色竖条
    bar = tk.Frame(header, bg=CYAN, width=4)
    bar.pack(side="left", fill="y", padx=(0, 10))
    txt = tk.Frame(header, bg=BG)
    txt.pack(side="left", fill="y")
    tk.Label(txt, text=title, bg=BG, fg=FG, font=TITLE_FONT, anchor="w").pack(anchor="w")
    if subtitle:
        tk.Label(txt, text=subtitle, bg=BG, fg=FG_MUTED, font=UI_FONT, anchor="w").pack(anchor="w")
    # 右侧状态灯
    lamp = tk.Canvas(header, width=16, height=16, bg=BG, highlightthickness=0)
    lamp.pack(side="right", padx=8)
    lamp_dot = lamp.create_oval(2, 2, 14, 14, fill=FG_MUTED, outline="")
    header._lamp = (lamp, lamp_dot)

    # 分隔线
    sep = tk.Frame(root, bg=BORDER, height=1)
    sep.pack(fill="x", padx=14, pady=(2, 8))

    content = tk.Frame(root, bg=BG)
    content.pack(fill="both", expand=True, padx=14, pady=(0, 10))
    return header, content


def set_lamp(header, color):
    """更新顶部状态灯颜色：GREEN/CYAN/AMBER/RED/FG_MUTED。"""
    try:
        lamp, dot = header._lamp
        lamp.itemconfig(dot, fill=color)
    except Exception:
        pass


def card(parent, title):
    """创建一个科技风分组卡片（LabelFrame），返回 frame。"""
    f = ttk.LabelFrame(parent, text=title, style="Card.TLabelframe", padding=8)
    return f


def stat_text(parent, height=10):
    """等宽数据展示框。"""
    return tk.Text(parent, height=height, font=MONO, bd=0, bg="#070b14",
                   fg=CYAN, insertbackground=CYAN, relief="flat", wrap="none")


def meter(parent, height=26):
    """电平/进度条 Canvas，返回 (canvas, bar_item, text_item)。"""
    c = tk.Canvas(parent, height=height, bg="#070b14", highlightthickness=0)
    bar = c.create_rectangle(0, 0, 0, height, fill=GREEN, width=0)
    txt = c.create_text(8, height // 2, text="-inf dBFS", anchor="w",
                        fill=FG, font=MONO_SM)
    return c, bar, txt


def update_meter(canvas, bar, txt, value, max_value, unit="dBFS"):
    w = canvas.winfo_width()
    frac = max(0.0, min(1.0, value / float(max_value))) if max_value else 0.0
    canvas.coords(bar, 0, 0, w * frac, canvas.winfo_height())
    color = RED if frac > 0.9 else (AMBER if frac > 0.7 else GREEN)
    canvas.itemconfig(bar, fill=color)
    return color


# ============================================================================ v7.6 自动缩放
# tkinter 没有浏览器式的 CSS zoom，这里用「ttk 样式字号 + 原生控件字体 + 行高」三件套：
# 1) 记录每个样式/控件的原始字号，缩放时按比例重设（不叠加、不累积误差）；
# 2) 自动模式监听 <Configure>，按窗口相对基准尺寸算比例，最大化/缩小窗口自动适配；
# 3) 可锁定固定档位（80% / 100% / 125% / 150%），满足投屏大屏与高分屏。
_SCALE_STYLES = (
    ".", "TFrame", "Card.TLabelframe", "Card.TLabelframe.Label",
    "TLabel", "Card.TLabel", "Muted.TLabel", "MutedCard.TLabel",
    "TEntry", "TCombobox", "TNotebook", "TNotebook.Tab",
    "TRadiobutton", "TCheckbutton", "TButton", "Accent.TButton",
    "Danger.TButton", "TScale", "Treeview", "Treeview.Heading",
)


class AutoScaler:
    def __init__(self, root, base=(1440, 900), low=0.75, high=1.5, on_change=None):
        self.root = root
        self.base = base
        self.low, self.high = low, high
        self.on_change = on_change or (lambda f: None)
        self.mode = "auto"                 # "auto" 或 float
        self.factor = 1.0
        self.style = ttk.Style()
        self.style_fonts = {}
        self._job = None
        self._applying = False
        self.snapshot()
        root.bind("<Configure>", self._on_configure, add="+")

    def snapshot(self):
        """采集各 ttk 样式的原始字号（只采一次，避免反复缩放累积）。"""
        fallback = {
            ".": UI_FONT, "TFrame": UI_FONT, "Card.TLabelframe": UI_FONT,
            "Card.TLabelframe.Label": UI_FONT_B, "TLabel": UI_FONT,
            "Card.TLabel": UI_FONT, "Muted.TLabel": UI_FONT,
            "MutedCard.TLabel": UI_FONT, "TEntry": UI_FONT,
            "TCombobox": UI_FONT, "TNotebook": UI_FONT,
            "TNotebook.Tab": UI_FONT, "TRadiobutton": UI_FONT,
            "TCheckbutton": UI_FONT, "TButton": UI_FONT,
            "Accent.TButton": UI_FONT_B, "Danger.TButton": UI_FONT,
            "TScale": UI_FONT, "Treeview": UI_FONT,
            "Treeview.Heading": UI_FONT_B,
        }
        for name in _SCALE_STYLES:
            try:
                f = self.style.lookup(name, "font")
                # 某些 Tk 版本 lookup 返回字体名字符串，此时用主题常量兜底
                if not (isinstance(f, (tuple, list)) and len(f) >= 2):
                    f = fallback.get(name)
                if isinstance(f, (tuple, list)) and len(f) >= 2:
                    self.style_fonts[name] = tuple(f)
            except Exception:
                pass
        self._scan(self.root)
        return self

    def _scan(self, parent):
        try:
            children = parent.winfo_children()
        except Exception:
            return
        for w in children:
            try:
                f = w.cget("font")
                if isinstance(f, (tuple, list)) and len(f) >= 2 and \
                        not hasattr(w, "_aivox_base_font"):
                    w._aivox_base_font = tuple(f)
            except Exception:
                pass
            self._scan(w)

    @staticmethod
    def _scaled(f, k):
        try:
            out = list(f)
            size = out[1]
            if isinstance(size, (int, float)):
                out[1] = max(6, int(round(size * k))) if size > 0 else \
                    min(-6, int(round(size * k)))
            return tuple(out)
        except Exception:
            return f

    def _on_configure(self, event=None):
        if self.mode != "auto" or self._applying:
            return
        if event is not None and getattr(event, "widget", None) is not self.root:
            return
        if self._job:
            try:
                self.root.after_cancel(self._job)
            except Exception:
                pass
        self._job = self.root.after(180, self._auto_compute)

    def _auto_compute(self):
        self._job = None
        if self.mode != "auto":
            return
        try:
            w = max(self.root.winfo_width(), 200)
            h = max(self.root.winfo_height(), 200)
        except Exception:
            return
        f = min(w / float(self.base[0]), h / float(self.base[1]))
        self.apply(max(self.low, min(self.high, f)))

    def apply(self, factor):
        """应用缩放比例；变化小于 2% 时跳过，避免抖动。"""
        try:
            f = max(self.low, min(self.high, float(factor)))
        except Exception:
            return
        if abs(f - self.factor) < 0.02:
            return
        self._applying = True
        try:
            for name, base_font in self.style_fonts.items():
                try:
                    self.style.configure(name, font=self._scaled(base_font, f))
                except Exception:
                    pass
            try:
                self.style.configure("Treeview", rowheight=max(18, int(round(26 * f))))
            except Exception:
                pass
            self._scan(self.root)      # 纳入新建控件

            def walk(p):
                try:
                    children = p.winfo_children()
                except Exception:
                    return
                for w in children:
                    bf = getattr(w, "_aivox_base_font", None)
                    if bf:
                        try:
                            w.configure(font=self._scaled(bf, f))
                        except Exception:
                            pass
                    walk(w)
            walk(self.root)
            self.factor = f
            self.on_change(f)
        finally:
            self._applying = False

    def set_mode(self, mode):
        """mode: 'auto' 或 0.8/1.0/1.25/1.5 等数字（也可传 '80%' 字符串）。"""
        if isinstance(mode, str):
            s = mode.strip()
            if s.lower() in ("auto", "自动", "自动缩放"):
                self.mode = "auto"
                self._auto_compute()
                return self.mode
            try:
                mode = float(s.rstrip("%")) / (100.0 if s.endswith("%") else 1.0)
            except Exception:
                self.mode = "auto"
                self._auto_compute()
                return self.mode
        self.mode = float(mode)
        self.apply(self.mode)
        return self.mode

    def label(self):
        return "自动 %d%%" % round(self.factor * 100) if self.mode == "auto" \
            else "%d%%" % round(self.factor * 100)
