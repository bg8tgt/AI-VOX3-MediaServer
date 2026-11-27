#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
console_v7.py —— AI-VOX3 MediaServer v7 管理控制台（分组胶囊导航 + 转发矩阵）

在 v6「分类导航式工作台」基础上扩展：
  · 来源池成为一等实体：来源中心可注册 / 编辑 / 删除 / 真实探测（后台线程）
  · 转发矩阵：来源 × 通道 绑定网格，点选循环切换 主源 → 备源 → 解绑
  · 级联拓扑：来源 → 通道 → 输出 三段图
  · 功能菜单按「分组卡片 + 胶囊按钮网格」布局语言重做（深色科技蓝不变）
  · 保留 v6 全部页面：总览 / 通道 / 场景向导 / 输入 / 输出 / 编码 / 地址 / 探测 / 设置 / 日志

纯标准库 tkinter，只依赖项目内既有模块，不修改任何其它文件。
"""
import os
import sys
import json
import time
import io
import shutil
import subprocess
import threading
import webbrowser
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog

import ui_theme as th
from av_server import auto_iface_ip
import camera_presets
import formats as FMT
import profiles as PF
import autodetect as AD
import zlm_server as Z
import dashboard_view as DV
import matrix_view as MV
import lan_discovery as LD

VERSION = "7.0.0"

# 全部页面（顺序决定 Frame 创建顺序；左侧胶囊导航按 NAV_GROUPS 分组引用）
PAGES = [
    "overview", "source", "matrix", "topo",
    "channels", "onecfg", "wizard", "input", "output", "encode",
    "address", "probe", "settings", "logs",
]
PAGE_TITLES = {
    "overview": "总览大屏", "source": "来源中心", "matrix": "转发矩阵", "topo": "级联拓扑",
    "channels": "通道控制", "onecfg": "通道设置", "wizard": "场景向导", "input": "输入采集", "output": "输出分发",
    "encode": "编码画质", "address": "地址与格式", "probe": "自动探测",
    "settings": "系统设置", "logs": "日志事件",
}

# ------------------------------------------------------------------ v7.4 功能合并
# 把「来源中心 + 输入采集 + 自动探测」合并为 1 个输入中心；
# 把「通道控制(列表) + 一通道一设置 + 级联拓扑」合并为 1 个通道管理；
# 把「输出分发 + 编码画质 + 地址与格式」合并为 1 个输出与格式。
# 合并用页内选项卡承载原页面（不删任何能力，只去重复入口），通道列表不再单独占左侧界面。
MERGES = {
    "input_center": [("source", "① 来源池"), ("input", "② 采集配置"), ("probe", "③ 本机探测")],
    "channel_center": [("channels", "① 通道列表"), ("onecfg", "② 单通道设置"), ("topo", "③ 级联拓扑")],
    "output_center": [("output", "① 输出分发（全选）"), ("encode", "② 编码画质"), ("address", "③ 地址与格式")],
}
SINGLE_VIEWS = ("overview", "matrix", "wizard", "settings", "logs")
VIEW_OF = {pg: vk for vk, tabs in MERGES.items() for pg, _lbl in tabs}

# v7.6「一次性直达」：取消 v7.5 的「功能直达」重复条目与「先点合并入口再切选项卡」
# 的二级操作。左侧按业务分组直接列出 14 个具体功能，点一次就落到对应页面，
# 且 show_page(具体页名) 会自动选中所属选项卡 —— 功能零缺失、操作零重复。
# 分组只做视觉归类，不是第二层菜单；通道在顶部选一次，全模块共用，不需重复设置。
NAV_GROUPS = [
    ("①", "输入中心", "Input Center", "来源 · 采集 · 探测（每项一次点击直达）", "3 项", [
        ("source", "来源中心"), ("input", "输入采集"), ("probe", "自动探测"),
    ]),
    ("②", "通道与转发", "Channel & Route", "通道控制 · 单通道设置 · 拓扑 · 矩阵", "4 项", [
        ("channels", "通道控制"), ("onecfg", "单通道设置"),
        ("topo", "级联拓扑"), ("matrix", "转发矩阵"),
    ]),
    ("③", "输出与场景", "Output & Scene", "输出全选 · 编码 · 地址 · 自定义场景", "4 项", [
        ("output", "输出分发"), ("encode", "编码画质"),
        ("address", "地址与格式"), ("wizard", "场景向导"),
    ]),
    ("④", "系统", "System", "设置 · 日志", "2 项", [
        ("settings", "系统设置"), ("logs", "日志事件"),
    ]),
]
# 14 个功能一次直达（导航胶囊文字即页面名，测试与真实点击行为一致）
DIRECT_PAGES = [k for _g in NAV_GROUPS for k, _l in _g[5]] + ["overview"]

# 低不透明度青色描边（tkinter 单控件无法设边框 alpha，用深青近似）
NAV_EDGE = "#164e63"
CAP_BG = th.BG_ELEV
CAP_SEL_BG = "#0e7490"
CAP_SEL_FG = "#ecfeff"

# 来源类型 / 输入格式（契约第 2 节）
SOURCE_TYPES = ("test", "capture", "screen", "camera", "ndi", "url", "relay")
SOURCE_FORMATS = ("lavfi", "dshow", "gdigrab", "rtsp", "rtmp", "hls",
                  "http-flv", "udp", "srt", "ndi")

# v7.1：来源类型中文显示映射（界面全中文；payload 仍写回英文值，兼容引擎与 API）
TYPE_CN = {
    "test": "测试源",
    "capture": "本机采集卡/HDMI",
    "screen": "屏幕采集",
    "camera": "网络摄像头",
    "ndi": "NDI源",
    "url": "网络拉流",
    "relay": "级联中继",
}
TYPE_BY_CN = {v: k for k, v in TYPE_CN.items()}

OUT_GROUPS = [
    ("UDP 分发（最低延迟 / IPTV / 一对多）", [
        ("multicast", "UDP 组播", "udp://@<组播组>:<端口>", "group/port/iface/ttl"),
        ("unicast", "UDP 单播", "udp://<目标IP>:<端口>（多个用逗号）", "unicast")]),
    ("HTTP 流（通用播放器 / 网页 / 手机）", [
        ("flv", "HTTP-FLV + WS-FLV", "http(s)://IP:端口/<app>/<stream>.flv", "无需参数"),
        ("hls", "HLS", "http://IP:端口/<app>/<stream>/index.m3u8", "无需参数")]),
    ("主动推流（嵌入 SRS / ZLM / 直播平台）", [
        ("rtmp", "RTMP 推流", "rtmp://host:1935/live/stream", "rtmp_url"),
        ("srt", "SRT 推流", "srt://host:port?mode=caller&latency=200", "srt_url")]),
    ("制作生态 / 本地留存", [
        ("ndi", "NDI 发送", "<NDI 源名称>（OBS/vMix 按名称发现）", "ndi_name"),
        ("record", "本地 TS 录制", "<路径>\\xxx.ts", "record_path")]),
]
SRC_LABELS = [
    ("test", "测试源", "内置彩条 + 1kHz 正弦，无需硬件"),
    ("capture", "本机设备", "USB 摄像头 / 采集卡 / HDMI / 麦克风（DirectShow）"),
    ("screen", "屏幕截屏", "全屏 / 指定窗口 / 指定区域，可带系统音频"),
    ("camera", "网络摄像头", "海康 / 宇视 / 大华 / TP-LINK 等 RTSP 预设"),
    ("ndi", "NDI 源", "OBS(obs-ndi) / vMix / NDI 编码器"),
    ("url", "网络拉流", "RTMP / RTSP / HLS / HTTP-FLV / UDP / SRT 转发"),
    ("relay", "级联中继", "本服务器其它流或 HTTP 端口（级联拓扑上游）"),
]

# v7.3：输入源再次简化归类 —— 7 种技术类型归为 4 个用户可选大类。
# 大类只用于「快速上手」，选中后写入该组默认具体类型；需要细调时用「具体方式」下拉切换，
# 引擎仍按具体 type 工作，source 值与 v6/v7 配置完全兼容。
SRC_GROUPS = [
    ("builtin", "测试信号", "test", "内置彩条 + 1kHz，无需任何硬件"),
    ("local",   "本机采集", "capture", "HDMI 采集卡 / USB 摄像头 / 屏幕画面 / 麦克风"),
    ("network", "网络视频", "camera", "IP 摄像头 / 网络拉流 / NDI 视频"),
    ("relay",   "级联中继", "relay", "复用本机其它通道或上游 HTTP 端口"),
]
SRC_GROUP_MEMBERS = {
    "builtin": ["test"],
    "local":   ["capture", "screen"],
    "network": ["camera", "url", "ndi"],
    "relay":   ["relay"],
}
SRC_GROUP_OF = {t: g for g, _l, _d, _t in SRC_GROUPS for t in SRC_GROUP_MEMBERS[g]}


def run_gui():
    root = tk.Tk()
    header, content = th.setup(
        root,
        "AI-VOX3 MediaServer  v7",
        "单一服务器 · 多通道 · 多来源 · 多格式 · 转发矩阵",
        size="1460x940", minsize=(1260, 760),
    )
    root.protocol("WM_DELETE_WINDOW", lambda: guard(on_close)())

    srv = Z.MediaServer(http_port=8090, on_log=lambda s: log(s),
                        on_event=lambda n, d: on_hook(n, d))
    store = srv.store
    state = {"index": None, "loading": False, "probe": None, "page": "overview",
             "save_timer": None, "nav": {}, "probing": False}
    preview_stops = []   # 所有预览窗口的停止标志（窗口关闭 / 程序退出时置位）

    # ================================================================ 顶部服务器条
    top = tk.Frame(content, bg=th.BG_CARD)
    top.pack(fill="x", pady=(0, 8))
    tk.Label(top, text="HTTP 端口", bg=th.BG_CARD, fg=th.FG_MUTED,
             font=th.UI_FONT).pack(side="left", padx=(10, 4))
    v_http = tk.StringVar(value=str(store.get("http_port", 8090)))
    tk.Entry(top, textvariable=v_http, width=7, bg=th.BG_ELEV, fg=th.FG,
             relief="flat", insertbackground=th.CYAN).pack(side="left", padx=2)
    btn_server = ttk.Button(top, text="▶ 启动服务器", style="Accent.TButton", width=14)
    btn_server.pack(side="left", padx=8)
    ttk.Separator(top, orient="vertical").pack(side="left", fill="y", padx=8)
    btn_all_start = ttk.Button(top, text="全部启动", width=10); btn_all_start.pack(side="left", padx=2)
    btn_all_stop = ttk.Button(top, text="全部停止", width=10); btn_all_stop.pack(side="left", padx=2)
    btn_save_now = ttk.Button(top, text="立即保存", width=10); btn_save_now.pack(side="left", padx=2)
    btn_web = ttk.Button(top, text="打开WEB管理", width=12); btn_web.pack(side="left", padx=2)
    lbl_server = tk.Label(top, text="● 服务器未启动", bg=th.BG_CARD, fg=th.FG_MUTED,
                          font=th.UI_FONT_B)
    lbl_server.pack(side="right", padx=12)

    # ================================================================ 主体：左导航 + 右工作区
    body = tk.Frame(content, bg=th.BG)
    body.pack(fill="both", expand=True)

    # ---- 左侧：分组卡片 + 胶囊网格 ----
    left = tk.Frame(body, bg=th.BG, width=352)
    left.pack(side="left", fill="y", padx=(0, 8))
    left.pack_propagate(False)
    nav_holder = tk.Frame(left, bg=th.BG)
    nav_holder.pack(fill="both", expand=True, side="left")

    def make_capsule(parent, key, text, col, row):
        b = tk.Button(parent, text=text, bg=CAP_BG, fg=th.CYAN,
                      font=th.UI_FONT, bd=0, relief="flat", cursor="hand2",
                      activebackground=NAV_EDGE, activeforeground=th.CYAN,
                      padx=6, pady=5,
                      command=lambda k=key: guard(lambda: show_page(k))())
        b.grid(row=row, column=col, sticky="ew", padx=4, pady=3)
        state["nav"][key] = b
        return b

    def nav_card(parent, num, cn, en, sub, count, items):
        """一张分组卡片：编号圆圈 + 中文·English + 副标题 + 右上角计数 + 胶囊网格。"""
        card = tk.Frame(parent, bg=th.BG_CARD, highlightbackground=NAV_EDGE,
                        highlightthickness=1)
        card.pack(fill="x", padx=(2, 10), pady=(0, 10))
        hdr = tk.Frame(card, bg=th.BG_CARD)
        hdr.pack(fill="x", padx=12, pady=(10, 4))
        tk.Label(hdr, text=num, bg=CAP_BG, fg=th.CYAN,
                 font=(th.UI_FONT[0], 16, "bold"), width=2).pack(side="left", padx=(0, 8))
        ttl = tk.Frame(hdr, bg=th.BG_CARD)
        ttl.pack(side="left", fill="y")
        tk.Label(ttl, text="%s · %s" % (cn, en), bg=th.BG_CARD, fg=th.FG,
                 font=th.UI_FONT_B, anchor="w").pack(anchor="w")
        tk.Label(ttl, text=sub, bg=th.BG_CARD, fg=th.FG_MUTED,
                 font=(th.UI_FONT[0], 9), anchor="w").pack(anchor="w")
        tk.Label(hdr, text=count, bg=th.BG_CARD, fg=th.CYAN,
                 font=(th.UI_FONT[0], 9)).pack(side="right", padx=(4, 0))
        grid = tk.Frame(card, bg=th.BG_CARD)
        grid.pack(fill="x", padx=8, pady=(2, 10))
        for i in range(4):
            grid.columnconfigure(i, weight=1)
        for i, (k, label) in enumerate(items):
            make_capsule(grid, k, label, i % 4, i // 4)
        return card

    # 总览大屏：置顶一步直达（顶部功能区 / 底部状态条还有同样入口）
    ov_card = tk.Frame(nav_holder, bg=th.BG_CARD, highlightbackground=NAV_EDGE,
                       highlightthickness=1)
    ov_card.pack(fill="x", padx=(2, 10), pady=(4, 10))
    ov_hdr = tk.Frame(ov_card, bg=th.BG_CARD)
    ov_hdr.pack(fill="x", padx=12, pady=(10, 4))
    tk.Label(ov_hdr, text="◎", bg=CAP_BG, fg=th.CYAN,
             font=(th.UI_FONT[0], 16, "bold"), width=2).pack(side="left", padx=(0, 8))
    tk.Label(ov_hdr, text="总览大屏 · Dashboard", bg=th.BG_CARD, fg=th.FG,
             font=th.UI_FONT_B).pack(side="left")
    ov_grid = tk.Frame(ov_card, bg=th.BG_CARD)
    ov_grid.pack(fill="x", padx=8, pady=(2, 10))
    ov_grid.columnconfigure(0, weight=1)
    make_capsule(ov_grid, "overview", "总览大屏", 0, 0)

    for grp in NAV_GROUPS:
        nav_card(nav_holder, *grp)

    # v7.4：通道列表不再作为独立左侧界面（多级列表易选错通道）。
    # 改为「当前通道」下拉选择器常驻顶部控制条 —— 每个功能模块都能直接切换，
    # 通道的增删/启停仍在通道管理页统一完成。
    tk.Label(nav_holder, text="当前通道在各模块顶部统一选择与管理",
             bg=th.BG, fg=th.FG_MUTED, font=(th.UI_FONT[0], 9),
             wraplength=320, justify="left").pack(anchor="w", padx=14, pady=(6, 2))

    right = tk.Frame(body, bg=th.BG)
    right.pack(side="left", fill="both", expand=True)

    # ---- 通道独立控制条（常驻）----
    ctrl = tk.Frame(right, bg=th.BG_CARD)
    ctrl.pack(fill="x", pady=(0, 8))
    tk.Label(ctrl, text="当前通道", bg=th.BG_CARD, fg=th.FG_MUTED,
             font=th.UI_FONT).pack(side="left", padx=(10, 2))
    ch_pick_var = tk.StringVar()
    ch_pick = ttk.Combobox(ctrl, textvariable=ch_pick_var, values=[], width=22, state="readonly")
    ch_pick.pack(side="left", padx=(2, 4))
    btn_ch_add = ttk.Button(ctrl, text="＋", width=3)
    btn_ch_add.pack(side="left", padx=(0, 1))
    btn_ch_del = ttk.Button(ctrl, text="－", width=3)
    btn_ch_del.pack(side="left", padx=(1, 6))
    lbl_ch_title = tk.Label(ctrl, text="当前通道：未选择", bg=th.BG_CARD, fg=th.CYAN,
                            font=th.UI_FONT_B)
    lbl_ch_title.pack(side="left", padx=(4, 12))
    btn_ch_start = ttk.Button(ctrl, text="▶ 启动", style="Accent.TButton", width=9)
    btn_ch_stop = ttk.Button(ctrl, text="■ 停止", style="Danger.TButton", width=9)
    btn_ch_restart = ttk.Button(ctrl, text="↻ 重启", width=9)
    btn_ch_enable = ttk.Button(ctrl, text="启用: 开", width=10)
    btn_ch_auto = ttk.Button(ctrl, text="自启: 关", width=10)
    btn_ch_service = ttk.Button(ctrl, text="独立服务: 关", width=13)
    for b in (btn_ch_start, btn_ch_stop, btn_ch_restart, btn_ch_enable, btn_ch_auto, btn_ch_service):
        b.pack(side="left", padx=2, pady=7)
    lbl_ch_state = tk.Label(ctrl, text="○ 空闲", bg=th.BG_CARD, fg=th.FG_MUTED,
                            font=th.UI_FONT_B)
    lbl_ch_state.pack(side="right", padx=12)

    # ---- v7.6 顶部功能区：总览大屏 + 自动缩放 + 局域网发现 ----
    # 「功能直达」重复条已取消：左侧 14 个具体功能胶囊一次点击直达，无需二次切换。
    v_zoom = tk.StringVar(value="自动")
    v_zoom2 = tk.StringVar(value="自动")
    ZOOMS = ("自动", "80%", "100%", "125%", "150%")
    lbl_zoom = lbl_zoom2 = lbl_lan = lbl_bottom_stat = None

    def sync_zoom_labels(f):
        t = "%d%%" % round(f * 100)
        for w in (lbl_zoom, lbl_zoom2):
            if w is not None:
                try:
                    w.config(text=("缩放 " if w is lbl_zoom else "自动缩放 ") + t)
                except Exception:
                    pass

    scaler = th.AutoScaler(root, base=(1460, 940), low=0.75, high=1.5,
                           on_change=sync_zoom_labels)

    def on_zoom(_=None, src=None):
        val = (src or v_zoom).get()
        scaler.set_mode(val)
        for var in (v_zoom, v_zoom2):
            if var.get() != val:
                var.set(val)
        sync_zoom_labels(scaler.factor)

    toolbar = tk.Frame(right, bg=th.BG_CARD, highlightbackground=NAV_EDGE,
                       highlightthickness=1)
    toolbar.pack(fill="x", pady=(0, 6))
    ttk.Button(toolbar, text="▣ 总览", width=10,
               command=lambda: guard(lambda: show_page("overview"))()).pack(
                   side="left", padx=6, pady=5)
    tk.Label(toolbar, text="14 项功能一次点击直达 · 通道一次选择全模块生效（无需重复设置）",
             bg=th.BG_CARD, fg=th.FG_MUTED, font=(th.UI_FONT[0], 9)).pack(
                 side="left", padx=6)
    lbl_lan = tk.Label(toolbar, text="局域网发现：待启动", bg=th.BG_CARD,
                       fg=th.CYAN, font=(th.UI_FONT[0], 9))
    lbl_lan.pack(side="left", padx=12)
    tk.Label(toolbar, text="自动缩放", bg=th.BG_CARD, fg=th.FG_MUTED,
             font=th.UI_FONT).pack(side="right", padx=(6, 2))
    cb_zoom = ttk.Combobox(toolbar, textvariable=v_zoom, values=ZOOMS,
                           width=8, state="readonly")
    cb_zoom.pack(side="right", padx=2, pady=4)
    cb_zoom.bind("<<ComboboxSelected>>", lambda e: on_zoom(src=v_zoom))
    lbl_zoom = tk.Label(toolbar, text="缩放 100%", bg=th.BG_CARD, fg=th.CYAN,
                        font=th.UI_FONT)
    lbl_zoom.pack(side="right", padx=(2, 8))

    pages_holder = tk.Frame(right, bg=th.BG)
    pages_holder.pack(fill="both", expand=True)

    # ---- v7.5：合并视图容器「先建」，页面从创建起就以正确的 host 为父容器 ----
    # 之前用 ttk.Notebook.add(pages[pg]) 重父化，Windows 上会出现：几何与
    # ismapped 都正常、但选项卡内容完全不绘制（屏幕空白），功能看起来全部丢失。
    # 改为自制选项卡 + pack/pack_forget 切换，全程不重父化，内容必定渲染。
    views = {}
    tab_hosts = {}
    tab_buttons = {}
    for _vk, _defs in MERGES.items():
        _holder = tk.Frame(pages_holder, bg=th.BG)
        _bar = tk.Frame(_holder, bg=th.BG)
        _bar.pack(fill="x", pady=(0, 3))
        _host = tk.Frame(_holder, bg=th.BG)
        _host.pack(fill="both", expand=True)
        views[_vk] = _holder
        tab_hosts[_vk] = _host
        tab_buttons[_vk] = {}
        for _pg, _label in _defs:
            _tb = tk.Button(_bar, text=_label, bg=CAP_BG, fg=th.CYAN, font=th.UI_FONT,
                            bd=0, relief="flat", cursor="hand2", padx=12, pady=5,
                            activebackground=NAV_EDGE, activeforeground=th.CYAN)
            _tb.pack(side="left", padx=3)
            tab_buttons[_vk][_pg] = _tb
    pages = {}
    for _k in PAGES:
        _parent = tab_hosts.get(VIEW_OF.get(_k), pages_holder)
        _f = tk.Frame(_parent, bg=th.BG)
        _f._page_key = _k          # 供功能可达性回归测试定位页面
        pages[_k] = _f
    for _k in SINGLE_VIEWS:
        views[_k] = pages[_k]

    # ---- 底部日志（常驻）----
    # v7.6：side=bottom + before=顶部服务器条，让底部区先分配空间，
    # 否则 expand 的工作区会把日志与底部状态条挤出可视区。
    log_card = th.card(content, "实时日志 / 事件（所有页面可见）")
    log_card.pack(side="bottom", fill="x", pady=(8, 0), before=top)
    txt = th.stat_text(log_card, height=4)
    txt.pack(fill="both", expand=True, padx=4, pady=4)

    # ---- v7.6 底部状态条：与顶部功能区一致的总览入口 + 自动缩放 ----
    bottom = tk.Frame(content, bg=th.BG_CARD, highlightbackground=NAV_EDGE,
                      highlightthickness=1)
    # 排在日志之前 → 位于窗口最底部，且优先获得空间
    bottom.pack(side="bottom", fill="x", pady=(6, 0), before=log_card)
    ttk.Button(bottom, text="▣ 总览", width=10,
               command=lambda: guard(lambda: show_page("overview"))()).pack(
                   side="left", padx=6, pady=4)
    lbl_bottom_stat = tk.Label(bottom, text="总览：0 通道 / 0.00 Mbps · 局域网发现待启动",
                               bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT)
    lbl_bottom_stat.pack(side="left", padx=10)
    lbl_zoom2 = tk.Label(bottom, text="自动缩放 100%", bg=th.BG_CARD,
                         fg=th.FG_MUTED, font=th.UI_FONT)
    lbl_zoom2.pack(side="right", padx=8)
    cb_zoom2 = ttk.Combobox(bottom, textvariable=v_zoom2, values=ZOOMS,
                            width=8, state="readonly")
    cb_zoom2.pack(side="right", padx=3)
    cb_zoom2.bind("<<ComboboxSelected>>", lambda e: on_zoom(src=v_zoom2))
    tk.Label(bottom, text="底部缩放", bg=th.BG_CARD, fg=th.FG_MUTED,
             font=th.UI_FONT).pack(side="right")

    # ================================================================ 通用辅助
    def log(msg):
        try:
            txt.insert("end", "[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
            txt.see("end")
            lines = int(txt.index("end-1c").split(".")[0])
            if lines > 300:
                txt.delete("1.0", "100.0")
        except Exception:
            pass

    def guard(fn, title="操作失败"):
        """所有按钮回调统一兜底：单个按钮异常绝不拖崩整个 GUI。"""
        def _wrap(*a, **k):
            try:
                return fn(*a, **k)
            except Exception as e:
                log("[异常] %s: %s" % (getattr(fn, "__name__", "?"), e))
                try:
                    messagebox.showerror(title, str(e))
                except Exception:
                    pass
        _wrap.__name__ = getattr(fn, "__name__", "guard")
        return _wrap

    def on_hook(name, data):
        if name in ("on_play", "on_publish", "on_stream_changed", "on_server_start"):
            log("[Hook] %s %s" % (name, str(data)[:90]))

    def entry(parent, row, col, label, var, width=22, readonly=False):
        tk.Label(parent, text=label, bg=th.BG_CARD, fg=th.FG_MUTED,
                 font=th.UI_FONT).grid(row=row, column=col, sticky="w", padx=6, pady=4)
        e = tk.Entry(parent, textvariable=var, width=width, bg=th.BG_ELEV, fg=th.FG,
                     readonlybackground=th.BG_ELEV, disabledbackground=th.BG_ELEV,
                     relief="flat", insertbackground=th.CYAN,
                     state="readonly" if readonly else "normal")
        e.grid(row=row, column=col + 1, sticky="w", padx=4, pady=4)
        return e

    def combo(parent, row, col, label, var, values, width=26, editable=False):
        tk.Label(parent, text=label, bg=th.BG_CARD, fg=th.FG_MUTED,
                 font=th.UI_FONT).grid(row=row, column=col, sticky="w", padx=6, pady=4)
        c = ttk.Combobox(parent, textvariable=var, values=list(values), width=width,
                         state="normal" if editable else "readonly")
        c.grid(row=row, column=col + 1, sticky="w", padx=4, pady=4)
        return c

    def copy_text(s, what="内容"):
        root.clipboard_clear(); root.clipboard_append(s)
        log("[复制] 已复制" + what + "到剪贴板")

    def current():
        i = state["index"]
        return srv.channel_by_index(i) if i is not None else None

    # ================================================================ 配置变量
    V = {}
    def sv(k, default=""):
        V[k] = tk.StringVar(value=str(default)); return V[k]
    def bv(k, default=False):
        V[k] = tk.BooleanVar(value=bool(default)); return V[k]

    sv("app", "live"); sv("stream", "ch1"); sv("name", "通道 1"); sv("source", "test")
    sv("src_group", "builtin")  # v7.3：输入大类（只驱动界面，实际类型仍写 V["source"]）
    sv("url", ""); sv("camera_url", ""); sv("brand", "hikvision"); sv("ip", "")
    sv("user", "admin"); sv("pwd", ""); sv("rtsp_port", "554"); sv("chn", "1")
    sv("stream_type", "main"); bv("use_ipc", False)
    sv("vdevice", ""); sv("mic", ""); sv("ndi_device", ""); sv("ndi_audio", "")
    sv("screen_mode", "desktop"); sv("screen_region", "0,0,1280,720")
    sv("window_title", ""); sv("screen_audio", "none")
    # v7.4：输出协议 / 格式默认内置全模式（8 种全选），按需在界面取消勾选即可
    for k, _lbl, _f, _p in [x for g in OUT_GROUPS for x in g[1]]:
        bv("out_" + k, True)
    sv("group", "239.255.43.101"); sv("port", "6001")
    sv("unicast", "127.0.0.1:6101"); sv("iface", auto_iface_ip() or "127.0.0.1"); sv("ttl", "1")
    sv("rtmp_url", ""); sv("srt_url", ""); sv("ndi_name", "AI-VOX3-CH1"); sv("record_path", "")
    sv("width", "1280"); sv("height", "720"); sv("fps", "25")
    sv("vbitrate", "2000"); sv("vcodec", "libx264"); sv("seconds", "0")
    sv("service_port", "0"); sv("profile_name", "")
    sv("hook_url", store.get("hook_url", "")); bv("auto_start_server", store.get("auto_start_server", True))
    bv("auto_restore", store.get("auto_restore_channels", True))
    bv("auto_start_channels", store.get("auto_start_channels", False))
    bv("auto_save", store.get("auto_save", True)); bv("watchdog", True)

    def _int(v, d=0):
        try:
            return int(str(v.get()).strip() or d)
        except Exception:
            return d

    # ---- v7.1：本机采集卡枚举（只读调用 sources._dshow_names，后台线程 + after 回主线程）----
    def enum_devices_into(cb, var, title="本机采集卡"):
        """后台枚举 DirectShow 设备并回填下拉框（含手动输入兜底），失败/无设备给中文提示。"""
        def worker():
            names = None
            try:
                names = srv.sources._dshow_names()
            except Exception as e:
                log("[采集卡] 枚举异常: %s" % e)
                names = None
            def done():
                # _dshow_names: None=枚举失败, []=无设备, list=设备名
                failed = names is None
                devices = [n for n in (names or []) if n]
                try:
                    cb.config(values=devices)
                except Exception:
                    pass
                if devices:
                    if var.get() not in devices:
                        var.set(devices[0])
                    log("[采集卡] 已枚举 %d 个设备" % len(devices))
                else:
                    tip = ("采集卡枚举失败，请稍后重试（也可在下方手动输入设备名）" if failed
                           else "未检测到采集卡，请确认已安装驱动（也可在下方手动输入设备名）")
                    log("[采集卡] " + tip)
                    try:
                        messagebox.showinfo(title, tip, parent=root)
                    except Exception:
                        pass
            root.after(0, guard(done, "采集卡枚举刷新失败"))
        threading.Thread(target=worker, daemon=True).start()

    # ---- v7.1：屏幕采集鼠标拖拽框选（全屏半透明遮罩 + Canvas）----
    def start_region_select():
        """按住左键拖拽框选，松开写回 V[screen_region]；Esc 取消。"""
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        sel = tk.Toplevel(root)
        sel.title("屏幕采集区域框选")
        sel.attributes("-fullscreen", True)
        sel.attributes("-alpha", 0.35)
        sel.attributes("-topmost", True)
        sel.configure(bg="#000000")
        canvas = tk.Canvas(sel, width=sw, height=sh, bg="#000000", highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        canvas.create_text(sw // 2, 46, text="按住鼠标左键拖拽框选采集区域，Esc 取消",
                           fill="#ecfeff", font=th.UI_FONT_B)
        drag = {"x0": 0, "y0": 0, "rect": None}

        def on_press(e):
            drag["x0"], drag["y0"] = e.x, e.y
            if drag["rect"]:
                canvas.delete(drag["rect"])
            drag["rect"] = canvas.create_rectangle(
                e.x, e.y, e.x, e.y, outline=th.CYAN, width=2,
                fill="#0e7490", stipple="gray50")

        def on_drag(e):
            if drag["rect"]:
                canvas.coords(drag["rect"], drag["x0"], drag["y0"], e.x, e.y)

        def on_release(e):
            xs = sorted((drag["x0"], e.x))
            ys = sorted((drag["y0"], e.y))
            x, y = xs[0], ys[0]
            w, h = max(2, xs[1] - xs[0]), max(2, ys[1] - ys[0])
            region = "%d,%d,%d,%d" % (x, y, w, h)
            V["screen_region"].set(region)
            log("[屏幕] 已框选采集区域 " + region)
            sel.destroy()

        def on_esc(_=None):
            log("[屏幕] 已取消框选")
            sel.destroy()

        canvas.bind("<ButtonPress-1>", on_press)
        canvas.bind("<B1-Motion>", on_drag)
        canvas.bind("<ButtonRelease-1>", on_release)
        sel.bind("<Escape>", on_esc)
        canvas.focus_set()

    # v7：来源绑定状态刷新函数（在「输入采集」页构建完成后赋值），fill_cfg 末尾会调用
    refresh_binding_ui = None

    def collect_cfg():
        # v7：当前通道的来源绑定字段必须随配置一起带出，
        # 避免在「输入采集」页编辑参数并回写后丢失来源绑定关系。
        ch = current()
        c = {
            "app": V["app"].get().strip() or "live", "stream": V["stream"].get().strip() or "ch1",
            "name": V["name"].get().strip(), "source": V["source"].get(),
            "outputs": [k for _g, items in OUT_GROUPS for k, _l, _f, _p in items if V["out_" + k].get()],
            "url": V["url"].get().strip(), "camera_url": V["camera_url"].get().strip(),
            "brand": V["brand"].get(), "ip": V["ip"].get().strip(), "user": V["user"].get().strip(),
            "pwd": V["pwd"].get().strip(), "rtsp_port": _int(V["rtsp_port"], 554),
            "channel": _int(V["chn"], 1), "stream_type": V["stream_type"].get(),
            "use_ipc": V["use_ipc"].get(),
            "vdevice": V["vdevice"].get().strip(), "mic": V["mic"].get().strip(),
            "ndi_device": V["ndi_device"].get().strip(), "ndi_audio": V["ndi_audio"].get().strip(),
            "screen_mode": V["screen_mode"].get(), "screen_region": V["screen_region"].get().strip(),
            "window_title": V["window_title"].get().strip(), "screen_audio": V["screen_audio"].get().strip(),
            "group": V["group"].get().strip(), "port": _int(V["port"], 6001),
            "unicast": V["unicast"].get().strip(), "iface": V["iface"].get().strip(),
            "ttl": _int(V["ttl"], 1), "rtmp_url": V["rtmp_url"].get().strip(),
            "srt_url": V["srt_url"].get().strip(), "ndi_name": V["ndi_name"].get().strip(),
            "record_path": V["record_path"].get().strip(),
            "width": _int(V["width"], 1280), "height": _int(V["height"], 720),
            "fps": _int(V["fps"], 25), "vbitrate": _int(V["vbitrate"], 2000),
            "vcodec": V["vcodec"].get(), "seconds": _int(V["seconds"], 0),
            "service_port": _int(V["service_port"], 0),
            "watchdog": V["watchdog"].get(), "realtime": True,
            # v7 四字段：原样保留当前通道的来源绑定状态（无通道时给安全默认值）
            "sources": list(ch.cfg.get("sources", []) or []) if ch else [],
            "active_source": ch.cfg.get("active_source", "") if ch else "",
            "failover": ch.cfg.get("failover", True) if ch else True,
            "relay_from": ch.cfg.get("relay_from", "") if ch else "",
        }
        return c

    def fill_cfg(cfg):
        state["loading"] = True
        get = lambda k, d="": cfg.get(k, d)
        for k in ("app", "stream", "name", "source", "url", "camera_url", "brand", "ip", "user", "pwd",
                  "rtsp_port", "chn", "stream_type", "vdevice", "mic", "ndi_device", "ndi_audio",
                  "screen_mode", "screen_region", "window_title", "screen_audio", "group", "port",
                  "unicast", "iface", "ttl", "rtmp_url", "srt_url", "ndi_name", "record_path",
                  "width", "height", "fps", "vbitrate", "vcodec", "seconds", "service_port"):
            if k not in V:
                continue
            src = {"chn": "channel", "rtsp_port": "rtsp_port"}.get(k, k)
            V[k].set(str(get(src, V[k].get())))
        V["use_ipc"].set(bool(get("use_ipc", False)))
        V["watchdog"].set(bool(get("watchdog", True)))
        outs = cfg.get("outputs", []) or []
        for _g, items in OUT_GROUPS:
            for k, _l, _f, _p in items:
                V["out_" + k].set(k in outs)
        state["loading"] = False
        V["src_group"].set(SRC_GROUP_OF.get(V["source"].get(), "builtin"))
        sync_source_ui()
        update_addr()
        if refresh_binding_ui:
            guard(refresh_binding_ui, "来源绑定状态刷新失败")()

    def on_edit(*_):
        if state["loading"] or not current():
            return
        ch = current()
        ch.set_cfg(collect_cfg(), apply_now=False)
        srv.mark_dirty()
        if state["save_timer"]:
            try:
                state["save_timer"].cancel()
            except Exception:
                pass
        t = threading.Timer(0.8, lambda: srv.save_state())
        t.daemon = True; t.start(); state["save_timer"] = t

    for var in V.values():
        try:
            var.trace_add("write", on_edit)
        except Exception:
            pass

    # ================================================================ 页 1：总览大屏
    p = pages["overview"]
    # 统计卡片行（DashboardView 之上，数据来自 srv.dashboard()，与 WEB 同源）
    stat_bar = tk.Frame(p, bg=th.BG)
    stat_bar.pack(fill="x", padx=4, pady=(4, 6))
    stat_vars = {}
    for _i, (_key, _cap) in enumerate((
            ("mbps", "总带宽 Mbps"), ("viewers", "总观众"),
            ("channels", "总通道/运行中"), ("sources", "来源池来源"),
            ("edges", "矩阵绑定边"), ("relay", "级联链"), ("uptime", "运行时长"))):
        _cell = tk.Frame(stat_bar, bg=th.BG_CARD, highlightbackground=NAV_EDGE,
                         highlightthickness=1)
        _cell.grid(row=0, column=_i, sticky="nsew", padx=3)
        stat_bar.columnconfigure(_i, weight=1)
        stat_vars[_key] = tk.StringVar(value="—")
        tk.Label(_cell, textvariable=stat_vars[_key], bg=th.BG_CARD, fg=th.CYAN,
                 font=th.UI_FONT_B, width=12, anchor="center").pack(padx=8, pady=(6, 0))
        tk.Label(_cell, text=_cap, bg=th.BG_CARD, fg=th.FG_MUTED,
                 font=(th.UI_FONT[0], 9), anchor="center").pack(padx=8, pady=(0, 6))

    def refresh_stat_cards():
        try:
            d = srv.dashboard()
        except Exception:
            return
        stat_vars["mbps"].set(str(d.get("bytes_speed_mbps", 0)))
        stat_vars["viewers"].set(str(d.get("readers", 0)))
        stat_vars["channels"].set("%s / %s" % (d.get("streams_total", 0),
                                               d.get("streams_running", 0)))
        stat_vars["sources"].set("%s (在线 %s)" % (d.get("source_count", 0),
                                                   d.get("source_online", 0)))
        stat_vars["edges"].set("%s (主 %s / 备 %s)" % (d.get("matrix_edges", 0),
                                                       d.get("matrix_primary", 0),
                                                       d.get("matrix_backup", 0)))
        stat_vars["relay"].set(str(d.get("relay_chains", 0)))
        _up = int(d.get("uptime", 0) or 0)
        stat_vars["uptime"].set("%d:%02d:%02d" % (_up // 3600, (_up % 3600) // 60, _up % 60))
        # v7.6：顶部 / 底部同步显示局域网发现状态（与 WEB 大屏同源）
        try:
            _lan = d.get("lan") or {}
            _t = "局域网发现：%s · %s:%s · 本机 %s · 同网服务器 %s 台" % (
                "已开启" if _lan.get("enabled") else "未开启",
                _lan.get("group", "239.255.43.199"), _lan.get("port", 45320),
                _lan.get("ip", "-"), _lan.get("peer_count", 0))
            if lbl_lan is not None:
                lbl_lan.config(text=_t)
            if lbl_bottom_stat is not None:
                lbl_bottom_stat.config(text="总览：%s 通道 / %s Mbps · %s" % (
                    d.get("streams_total", 0), d.get("bytes_speed_mbps", 0), _t))
        except Exception:
            pass

    dash = DV.DashboardView(p, srv)
    dash.widget().pack(fill="both", expand=True)

    # ================================================================ 页 2：来源中心（v7 新增）
    p = pages["source"]
    src_bar = tk.Frame(p, bg=th.BG_CARD); src_bar.pack(fill="x", pady=(0, 6))
    tk.Label(src_bar, text="来源池：注册 / 编辑 / 删除 / 真实探测（后台线程，不卡界面）",
             bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT_B).pack(side="left", padx=10, pady=8)
    lbl_src_status = tk.Label(src_bar, text="", bg=th.BG_CARD, fg=th.FG_MUTED,
                              font=th.MONO_SM)
    lbl_src_status.pack(side="left", padx=10)
    btn_src_add = ttk.Button(src_bar, text="＋ 新增来源", style="Accent.TButton", width=12)
    btn_src_edit = ttk.Button(src_bar, text="编辑", width=8)
    btn_src_del = ttk.Button(src_bar, text="删除", style="Danger.TButton", width=8)
    btn_src_probe = ttk.Button(src_bar, text="探测选中", width=10)
    btn_src_probe_all = ttk.Button(src_bar, text="全部探测", width=10)
    btn_src_refresh = ttk.Button(src_bar, text="刷新", width=8)
    for b in (btn_src_add, btn_src_edit, btn_src_del, btn_src_probe,
              btn_src_probe_all, btn_src_refresh):
        b.pack(side="right", padx=3, pady=7)

    src_wrap = tk.Frame(p, bg=th.BG); src_wrap.pack(fill="both", expand=True)
    src_cols = ("id", "name", "type", "format", "health", "enabled", "refs", "note")
    src_tv = ttk.Treeview(src_wrap, columns=src_cols, show="headings", height=13)
    src_heads = {"id": ("ID", 82), "name": ("名称", 170), "type": ("类型", 76),
                 "format": ("格式", 84), "health": ("健康", 76), "enabled": ("启用", 56),
                 "refs": ("引用数", 64), "note": ("备注 / 最近错误", 300)}
    for c in src_cols:
        src_tv.heading(c, text=src_heads[c][0]); src_tv.column(c, width=src_heads[c][1], anchor="w")
    src_sb = ttk.Scrollbar(src_wrap, orient="vertical", command=src_tv.yview)
    src_tv.configure(yscrollcommand=src_sb.set)
    src_tv.pack(side="left", fill="both", expand=True); src_sb.pack(side="right", fill="y")
    src_tv.tag_configure("online", foreground=th.GREEN)
    src_tv.tag_configure("offline", foreground=th.RED)
    src_tv.tag_configure("unknown", foreground=th.AMBER)
    src_tv.tag_configure("disabled", foreground=th.FG_MUTED)
    src_detail = th.stat_text(p, height=5); src_detail.pack(fill="x", pady=(6, 0))
    source_ids = []  # 与 Treeview 行一一对应

    def selected_source_id():
        sel = src_tv.selection()
        if not sel:
            return None
        idx = src_tv.index(sel[0])
        return source_ids[idx] if 0 <= idx < len(source_ids) else None

    def refresh_source_table():
        source_ids.clear(); src_tv.delete(*src_tv.get_children())
        items = srv.sources.to_list()
        for s in items:
            sid = str(s.get("id", ""))
            source_ids.append(sid)
            cfg = s.get("cfg") or {}
            note = ",".join(s.get("tags") or []) or str(cfg.get("note", "") or "")
            if s.get("last_error"):
                note = ("%s | %s" % (note, s["last_error"]))[:120]
            h = str(s.get("health", "unknown") or "unknown")
            tag = ("disabled",) if not s.get("enabled", True) else (
                "online",) if h == "online" else ("offline",) if h == "offline" else ("unknown",)
            type_cn = TYPE_CN.get(s.get("type", ""), s.get("type", ""))
            src_tv.insert("", "end", values=(
                sid, s.get("name", ""), type_cn, s.get("format", ""),
                h, "启用" if s.get("enabled", True) else "停用",
                len(s.get("refs") or []), note[:46]), tags=tag)
        lbl_src_status.config(text="共 %d 个来源" % len(items))
        sel = selected_source_id()
        src_detail.delete("1.0", "end")
        if sel:
            s = srv.sources.get(sel)
            if s:
                src_detail.insert("1.0", json.dumps(s, ensure_ascii=False, indent=2))

    src_tv.bind("<<TreeviewSelect>>", lambda e: guard(refresh_source_table)())

    def source_dialog(sid=None):
        """新增 / 编辑来源弹窗。"""
        src = srv.sources.get(sid) if sid else None
        dlg = tk.Toplevel(root)
        dlg.title(("编辑来源 " + sid) if src else "新增来源")
        dlg.configure(bg=th.BG)
        dlg.transient(root); dlg.grab_set()
        dlg.geometry("560x560+340+120")
        dlg.resizable(False, False)
        f = tk.Frame(dlg, bg=th.BG_CARD, padx=14, pady=12)
        f.pack(fill="both", expand=True, padx=12, pady=12)
        f.columnconfigure(1, weight=1)
        v_name = tk.StringVar(value=(src or {}).get("name", ""))
        _type_en0 = (src or {}).get("type", "test")
        v_type = tk.StringVar(value=TYPE_CN.get(_type_en0, _type_en0))
        v_format = tk.StringVar(value=(src or {}).get("format", "lavfi"))
        v_url = tk.StringVar(value=(src or {}).get("url", ""))
        v_device = tk.StringVar(value=(src or {}).get("device", ""))
        v_tags = tk.StringVar(value=",".join((src or {}).get("tags", []) or []))
        v_enabled = tk.BooleanVar(value=(src or {}).get("enabled", True))
        cfg0 = (src or {}).get("cfg", {})
        v_cfg = tk.StringVar()
        try:
            cfg_text0 = json.dumps(cfg0, ensure_ascii=False, indent=2) if isinstance(cfg0, dict) else str(cfg0)
        except Exception:
            cfg_text0 = "{}"
        tk.Label(f, text="来源名称", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).grid(row=0, column=0, sticky="w", pady=4)
        tk.Entry(f, textvariable=v_name, bg=th.BG_ELEV, fg=th.FG, relief="flat", insertbackground=th.CYAN).grid(row=0, column=1, sticky="ew", pady=4)
        tk.Label(f, text="类型", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).grid(row=1, column=0, sticky="w", pady=4)
        ttk.Combobox(f, textvariable=v_type, values=list(TYPE_CN.values()), state="readonly").grid(row=1, column=1, sticky="ew", pady=4)
        tk.Label(f, text="输入格式", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).grid(row=2, column=0, sticky="w", pady=4)
        ttk.Combobox(f, textvariable=v_format, values=SOURCE_FORMATS, state="normal").grid(row=2, column=1, sticky="ew", pady=4)
        lbl_url = tk.Label(f, text="URL（网络摄像头 / 网络拉流必填）", bg=th.BG_CARD,
                           fg=th.FG_MUTED, font=th.UI_FONT)
        lbl_url.grid(row=3, column=0, sticky="w", pady=4)
        ent_url = tk.Entry(f, textvariable=v_url, bg=th.BG_ELEV, fg=th.FG,
                           relief="flat", insertbackground=th.CYAN)
        ent_url.grid(row=3, column=1, sticky="ew", pady=4)
        tk.Label(f, text="设备名（可手动输入）", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).grid(row=4, column=0, sticky="w", pady=4)
        tk.Entry(f, textvariable=v_device, bg=th.BG_ELEV, fg=th.FG, relief="flat", insertbackground=th.CYAN).grid(row=4, column=1, sticky="ew", pady=4)
        # 本机采集卡/HDMI：仅当类型=capture 时显示下拉枚举区（含手动输入兜底）
        lbl_cap = tk.Label(f, text="本机采集卡", bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT)
        cb_cap = ttk.Combobox(f, textvariable=v_device, values=[], width=30, state="normal")
        btn_enum_cap = ttk.Button(f, text="⌕ 枚举采集卡", width=14,
                                  command=guard(lambda: enum_devices_into(cb_cap, v_device), "枚举采集卡失败"))
        def on_type_change(*_):
            # v7.7：网络摄像头 / 网络拉流时 URL 必填，标签高亮提示
            if v_type.get() in (TYPE_CN["camera"], TYPE_CN["url"]):
                lbl_url.config(text="URL（★必填：网络摄像头 / 网络拉流需地址）",
                               fg=th.AMBER)
                if not v_url.get().strip():
                    ent_url.focus_set()
            else:
                lbl_url.config(text="URL（网络摄像头 / 网络拉流必填）", fg=th.FG_MUTED)
            if v_type.get() == TYPE_CN["capture"]:
                lbl_cap.grid(row=5, column=0, sticky="w", pady=4)
                cb_cap.grid(row=5, column=1, sticky="ew", pady=4)
                btn_enum_cap.grid(row=5, column=2, sticky="w", padx=4, pady=4)
            else:
                lbl_cap.grid_forget(); cb_cap.grid_forget(); btn_enum_cap.grid_forget()
        v_type.trace_add("write", on_type_change)
        tk.Label(f, text="标签（逗号分隔）", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).grid(row=6, column=0, sticky="w", pady=4)
        tk.Entry(f, textvariable=v_tags, bg=th.BG_ELEV, fg=th.FG, relief="flat", insertbackground=th.CYAN).grid(row=6, column=1, sticky="ew", pady=4)
        tk.Checkbutton(f, text="启用", variable=v_enabled, bg=th.BG_CARD, fg=th.FG,
                       selectcolor=th.BG_ELEV, font=th.UI_FONT).grid(row=7, column=1, sticky="w", pady=4)
        tk.Label(f, text="cfg（JSON：转成 ffmpeg 输入参数的配置片段）", bg=th.BG_CARD,
                 fg=th.CYAN, font=th.UI_FONT_B).grid(row=8, column=0, columnspan=3, sticky="w", pady=(8, 2))
        txt_cfg = tk.Text(f, height=9, bg="#070b14", fg=th.CYAN, insertbackground=th.CYAN,
                          relief="flat", font=th.MONO_SM, wrap="word")
        txt_cfg.grid(row=9, column=0, columnspan=3, sticky="nsew", pady=2)
        txt_cfg.insert("1.0", cfg_text0)
        f.rowconfigure(9, weight=1)
        btn_frame = tk.Frame(dlg, bg=th.BG); btn_frame.pack(fill="x", padx=12, pady=(0, 12))
        v_cfg.set("")  # 占位，实际从 txt_cfg 读取
        on_type_change()  # 初始化采集卡区显隐

        def do_save():
            raw = txt_cfg.get("1.0", "end").strip() or "{}"
            try:
                cfg = json.loads(raw)
                if not isinstance(cfg, dict):
                    raise ValueError("cfg 必须是 JSON 对象")
            except Exception as e:
                messagebox.showerror("cfg 非法", "请填写合法 JSON 对象：\n%s" % e, parent=dlg)
                return
            type_cn = v_type.get().strip()
            type_en = TYPE_BY_CN.get(type_cn, type_cn)  # 中文 → 引擎值（未知值原样兼容）
            payload = {
                "name": v_name.get().strip(), "type": type_en,
                "format": v_format.get().strip(), "url": v_url.get().strip(),
                "device": v_device.get().strip(), "cfg": cfg,
                "tags": [x.strip() for x in v_tags.get().split(",") if x.strip()],
                "enabled": v_enabled.get(),
            }
            if not payload["name"]:
                messagebox.showwarning("提示", "请填写来源名称", parent=dlg)
                return
            # v7.7：网络摄像头 / 网络拉流必须填地址
            if type_en in ("camera", "url") and not payload["url"]:
                messagebox.showwarning(
                    "提示", "网络摄像头 / 网络拉流必须填入地址（URL）\n"
                    "例如：rtsp://192.168.1.64:554/… 或 rtmp://… 或 http://…", parent=dlg)
                return
            try:
                if src:
                    srv.sources.update(sid, payload)
                    restarted = srv.restart_channels_of_source(sid)
                    log("[来源] 已编辑 %s%s" % (
                        sid, ("（已重启 %d 个使用该来源的通道：%s）"
                              % (len(restarted), ",".join(restarted))) if restarted else "（无运行中通道引用，改动已保存）"))
                else:
                    new_id, err = srv.add_source(payload)
                    if not new_id:
                        messagebox.showerror("错误", err or "新增失败", parent=dlg)
                        return
                    log("[来源] 已新增 %s" % new_id)
                srv.mark_dirty()
                refresh_source_table()
                dlg.destroy()
            except ValueError as ve:
                messagebox.showwarning("提示", str(ve), parent=dlg)
            except Exception as e:
                messagebox.showerror("保存失败", str(e), parent=dlg)

        ttk.Button(btn_frame, text="保存", style="Accent.TButton", width=12,
                   command=guard(do_save, "保存失败")).pack(side="right", padx=6)
        ttk.Button(btn_frame, text="取消", width=10,
                   command=dlg.destroy).pack(side="right", padx=6)

    def probe_sources(ids=None):
        """后台线程探测；完成后 root.after 回主线程刷新表格（tkinter 非线程安全）。"""
        if state["probing"]:
            messagebox.showinfo("提示", "正在探测中，请稍候…")
            return
        state["probing"] = True
        lbl_src_status.config(text="探测中…（ffprobe 短连，约数秒）")
        for b in (btn_src_probe, btn_src_probe_all):
            b.config(state="disabled")

        def worker():
            err = None
            try:
                if ids is None:
                    srv.sources.probe_all()
                else:
                    for sid in ids:
                        srv.sources.probe(sid)
            except Exception as e:
                err = str(e)
            def done():
                state["probing"] = False
                for b in (btn_src_probe, btn_src_probe_all):
                    b.config(state="normal")
                if err:
                    log("[来源探测] 失败: " + err)
                else:
                    log("[来源探测] 完成：%s" % ("全部来源" if ids is None else ",".join(ids)))
                refresh_source_table()
            root.after(0, guard(done, "探测刷新失败"))
        threading.Thread(target=worker, daemon=True).start()

    # ================================================================ 页 3：转发矩阵（v7 新增）
    p = pages["matrix"]
    mx_bar = tk.Frame(p, bg=th.BG_CARD); mx_bar.pack(fill="x", pady=(0, 6))
    tk.Label(mx_bar, text="点单元格循环切换：○ 未绑定 → ● 主源 → ◐ 备源 → 解绑",
             bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT_B).pack(side="left", padx=10, pady=8)
    btn_mx_refresh = ttk.Button(mx_bar, text="刷新矩阵", width=10)
    btn_mx_refresh.pack(side="right", padx=3, pady=7)
    btn_mx_setactive = ttk.Button(mx_bar, text="设选中为主源", width=14)
    btn_mx_setactive.pack(side="right", padx=3, pady=7)
    tk.Label(mx_bar, text="通道", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).pack(side="right", padx=(8, 2))
    v_fail_ch = tk.StringVar()
    cb_fail = ttk.Combobox(mx_bar, textvariable=v_fail_ch, width=16, state="readonly")
    cb_fail.pack(side="right", padx=2, pady=7)
    btn_mx_fail = ttk.Button(mx_bar, text="主备切换", width=10)
    btn_mx_fail.pack(side="right", padx=3, pady=7)
    mx_channels = []  # 与下拉框选项对应

    def refresh_matrix_data():
        try:
            m = srv.matrix.matrix()
        except Exception:
            m = {}
        mv.set_data(m)
        nonlocal_helpers = list(m.get("channels") or [])
        mx_channels[:] = nonlocal_helpers
        cb_fail.config(values=mx_channels)
        if mx_channels and v_fail_ch.get() not in mx_channels:
            v_fail_ch.set(mx_channels[0])

    def on_cell_click(src_id, channel_key, role):
        """主源 → 备源 → 解绑 三态循环。"""
        def do():
            if role == "none":
                srv.matrix.bind(src_id, channel_key, "primary")
                log("[矩阵] %s → %s 绑定为主源" % (src_id, channel_key))
            elif role == "primary":
                srv.matrix.bind(src_id, channel_key, "backup")
                log("[矩阵] %s → %s 降为备源" % (src_id, channel_key))
            else:
                srv.matrix.unbind(src_id, channel_key)
                log("[矩阵] %s → %s 解绑" % (src_id, channel_key))
            srv.mark_dirty()
            refresh_matrix_data()
        guard(do, "矩阵操作失败")()

    mv = MV.MatrixView(p, on_cell_click=on_cell_click)
    mv.pack(fill="both", expand=True)

    def matrix_failover():
        ch = v_fail_ch.get().strip()
        if not ch:
            messagebox.showinfo("提示", "请先选择通道")
            return
        nxt = srv.matrix.failover(ch)
        srv.mark_dirty()
        refresh_matrix_data()
        if nxt:
            log("[矩阵] %s 主备切换 → %s" % (ch, nxt))
        else:
            log("[矩阵] %s 无可切换的备源" % ch)

    def matrix_set_active():
        sel = mv.get_selection()
        if not sel:
            messagebox.showinfo("提示", "请先在矩阵中点击选中一个单元格")
            return
        src_id, ch, _role = sel
        srv.matrix.set_active(ch, src_id)
        srv.mark_dirty()
        refresh_matrix_data()
        log("[矩阵] %s 激活来源 → %s" % (ch, src_id))

    # ================================================================ 页 4：级联拓扑（v7 新增）
    p = pages["topo"]
    tp_bar = tk.Frame(p, bg=th.BG_CARD); tp_bar.pack(fill="x", pady=(0, 6))
    tk.Label(tp_bar, text="拓扑：来源节点 → 通道节点 → 输出节点（数据来自转发矩阵）",
             bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT_B).pack(side="left", padx=10, pady=8)
    btn_tp_refresh = ttk.Button(tp_bar, text="刷新拓扑", width=10)
    btn_tp_refresh.pack(side="right", padx=3, pady=7)
    tp_pane = tk.PanedWindow(p, orient="vertical", bg=th.BG, sashwidth=5)
    tp_pane.pack(fill="both", expand=True)
    tp_top = tk.Frame(tp_pane, bg=th.BG); tp_bottom = tk.Frame(tp_pane, bg=th.BG)
    tp_pane.add(tp_top, height=320); tp_pane.add(tp_bottom)

    tk.Label(tp_top, text="节点（来源 / 通道 / 输出）", bg=th.BG, fg=th.FG_MUTED,
             font=th.UI_FONT).pack(anchor="w", padx=6, pady=(2, 2))
    node_tv = ttk.Treeview(tp_top, columns=("kind", "id", "label", "extra"),
                           show="headings", height=10)
    for c, lab, w in (("kind", "类型", 90), ("id", "节点ID", 220),
                      ("label", "名称", 240), ("extra", "状态 / 协议", 180)):
        node_tv.heading(c, text=lab); node_tv.column(c, width=w, anchor="w")
    nsb = ttk.Scrollbar(tp_top, orient="vertical", command=node_tv.yview)
    node_tv.configure(yscrollcommand=nsb.set)
    node_tv.pack(side="left", fill="both", expand=True); nsb.pack(side="right", fill="y")
    node_tv.tag_configure("source", foreground=th.CYAN)
    node_tv.tag_configure("channel", foreground=th.GREEN)
    node_tv.tag_configure("output", foreground=th.AMBER)

    tk.Label(tp_bottom, text="连线（来源 → 通道 → 输出）", bg=th.BG, fg=th.FG_MUTED,
             font=th.UI_FONT).pack(anchor="w", padx=6, pady=(6, 2))
    link_tv = ttk.Treeview(tp_bottom, columns=("src", "dst", "kind", "role", "active"),
                           show="headings", height=8)
    for c, lab, w in (("src", "起点", 230), ("dst", "终点", 230),
                      ("kind", "类别", 160), ("role", "角色", 90), ("active", "激活", 70)):
        link_tv.heading(c, text=lab); link_tv.column(c, width=w, anchor="w")
    lsb = ttk.Scrollbar(tp_bottom, orient="vertical", command=link_tv.yview)
    link_tv.configure(yscrollcommand=lsb.set)
    link_tv.pack(side="left", fill="both", expand=True); lsb.pack(side="right", fill="y")
    lbl_tp_stat = tk.Label(p, text="", bg=th.BG, fg=th.FG_MUTED, font=th.MONO_SM, anchor="w")
    lbl_tp_stat.pack(fill="x", padx=6, pady=(4, 0))

    def refresh_topo():
        node_tv.delete(*node_tv.get_children())
        link_tv.delete(*link_tv.get_children())
        try:
            topo = srv.matrix.topology()
        except Exception:
            topo = {}
        nodes = topo.get("nodes", []) or []
        links = topo.get("links", []) or []
        for n in nodes:
            kind = str(n.get("kind", ""))
            extra = n.get("health") or n.get("protocol") or n.get("type") or ""
            node_tv.insert("", "end", values=(kind, n.get("id", ""), n.get("label", ""), extra),
                           tags=(kind,) if kind in ("source", "channel", "output") else ())
        for lk in links:
            link_tv.insert("", "end", values=(
                lk.get("source", ""), lk.get("target", ""), lk.get("kind", ""),
                lk.get("role", "-"), "是" if lk.get("active") else "否"))
        # outputs 段摘要
        try:
            outs = srv.matrix.matrix().get("outputs", []) or []
        except Exception:
            outs = []
        out_count = sum(len(o.get("outputs", []) or []) for o in outs if isinstance(o, dict))
        lbl_tp_stat.config(text="来源 %d · 通道 %d · 输出 %d · 连线 %d" % (
            sum(1 for n in nodes if n.get("kind") == "source"),
            sum(1 for n in nodes if n.get("kind") == "channel"),
            out_count, len(links)))
        if not nodes and not links:
            node_tv.insert("", "end", values=("—", "—", "暂无拓扑，请先在转发矩阵绑定来源", "—"))

    # ================================================================ 页 5：通道控制（复用 v6）
    p = pages["channels"]
    bar = tk.Frame(p, bg=th.BG_CARD); bar.pack(fill="x", pady=(0, 6))
    tk.Label(bar, text="多通道自由增删：启停 / 重启 / 启用 / 自动启动 / 独立服务端口 / 状态与错误",
             bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).pack(side="left", padx=10, pady=8)
    btn_ch_new = ttk.Button(bar, text="＋ 新建通道", style="Accent.TButton", width=13)
    btn_ch_new.pack(side="left", padx=3, pady=7)
    btn_ch_del_cur = ttk.Button(bar, text="删除当前通道", style="Danger.TButton", width=14)
    btn_ch_del_cur.pack(side="left", padx=3, pady=7)
    btn_ch_copy = ttk.Button(bar, text="复制当前通道", width=14)
    btn_ch_copy.pack(side="left", padx=3, pady=7)
    btn_ch_preview = ttk.Button(bar, text="▣ 预览", style="Accent.TButton", width=9)
    btn_ch_preview.pack(side="left", padx=3, pady=7)
    btn_ch_rename = ttk.Button(bar, text="重命名流ID", width=12); btn_ch_rename.pack(side="right", padx=4)
    btn_ch_refresh = ttk.Button(bar, text="刷新状态", width=10); btn_ch_refresh.pack(side="right", padx=4)
    tree_wrap = tk.Frame(p, bg=th.BG); tree_wrap.pack(fill="both", expand=True)
    cols = ("key", "state", "enabled", "auto", "source", "outputs", "port", "uptime", "packets", "error")
    tv = ttk.Treeview(tree_wrap, columns=cols, show="headings", height=14)
    heads = {"key": ("通道 app/stream", 150), "state": ("状态", 90), "enabled": ("启用", 60),
             "auto": ("自启", 60), "source": ("输入", 90), "outputs": ("输出协议", 230),
             "port": ("独立端口", 90), "uptime": ("运行秒", 80), "packets": ("TS包", 90),
             "error": ("最近错误", 260)}
    for c in cols:
        tv.heading(c, text=heads[c][0]); tv.column(c, width=heads[c][1], anchor="w")
    vs = ttk.Scrollbar(tree_wrap, orient="vertical", command=tv.yview)
    tv.configure(yscrollcommand=vs.set); tv.pack(side="left", fill="both", expand=True); vs.pack(side="right", fill="y")
    tv.tag_configure("run", foreground=th.GREEN)
    tv.tag_configure("err", foreground=th.RED)
    tv.tag_configure("off", foreground=th.FG_MUTED)
    detail = th.stat_text(p, height=6); detail.pack(fill="x", pady=(6, 0))

    def refresh_channels():
        tv.delete(*tv.get_children())
        for ch in srv.channels:
            i = ch.control_info()
            tv.insert("", "end", values=(i["key"], i["state"], "是" if i["enabled"] else "否",
                      "是" if i["autostart"] else "否", i["source"], ",".join(i["outputs"]),
                      i["service_port"] or "-", i["uptime"], i["stats"]["packets"],
                      (i["last_error"] or "-")[:44]),
                      tags=("err" if i["state"] == "error" else
                            "run" if i["running"] else "off",))
        ch = current()
        if ch:
            i = ch.control_info()
            detail.delete("1.0", "end")
            detail.insert("1.0", json.dumps(i, ensure_ascii=False, indent=2))
        # v7.4：通道列表下放到顶部统一选择器（每个模块可见，不再单独占左侧界面）
        labels = []
        for c in srv.channels:
            i = c.control_info()
            mark = "●" if i["running"] else ("!" if i["state"] == "error" else "○")
            labels.append("%s %s" % (mark, i["key"]))
        try:
            ch_pick.config(values=labels)
            if state["index"] is not None and state["index"] < len(labels):
                ch_pick_var.set(labels[state["index"]])
            elif labels:
                ch_pick_var.set("")
        except Exception:
            pass
        if ch:
            lbl_ch_title.config(text="当前通道：%s  (%s)" % (ch.control_info()["key"],
                                 ch.cfg.get("scene_name", ch.cfg.get("name", ""))))
            i = ch.control_info()
            lbl_ch_state.config(text="● %s  %s" % (i["state"], ("%.2f Mbps" % i["stats"]["mbps"]) if i["running"] else ""),
                                fg=th.GREEN if i["running"] else (th.RED if i["state"] == "error" else th.FG_MUTED))
            btn_ch_enable.config(text="启用: %s" % ("开" if i["enabled"] else "关"))
            btn_ch_auto.config(text="自启: %s" % ("开" if i["autostart"] else "关"))
            btn_ch_service.config(text="独立服务: %s" % ("开" if i["service_online"] else "关"))
        else:
            lbl_ch_title.config(text="当前通道：未选择")
            lbl_ch_state.config(text="○ 空闲", fg=th.FG_MUTED)

    # ================================================================ 页 6：场景向导（复用 v6）
    p = pages["wizard"]
    wtop = th.card(p, "① 按用途选择组合分类（输入源 × 输出协议 × 编码参数成套）")
    wtop.pack(fill="x", padx=4, pady=4)
    v_cat = tk.StringVar(value=PF.CATEGORIES[0])
    cat_frame = tk.Frame(wtop, bg=th.BG_CARD); cat_frame.pack(fill="x", pady=4)
    # v7.4：分类含「全部」与「自定义」（自定义场景可保存 / 套用）
    wizard_cats = list(PF.CATEGORIES) + ["自定义", "全部"]
    for c in wizard_cats:
        tk.Radiobutton(cat_frame, text=c, variable=v_cat, value=c, bg=th.BG_CARD, fg=th.FG,
                       selectcolor=th.BG_ELEV, activebackground=th.BG_CARD, font=th.UI_FONT,
                       command=lambda: guard(refresh_scenes)()).pack(side="left", padx=8)
    scene_wrap = tk.Frame(p, bg=th.BG); scene_wrap.pack(fill="both", expand=True, padx=4)
    sc_tv = ttk.Treeview(scene_wrap, columns=("name", "desc", "need"), show="headings", height=9)
    for c, lab, w in (("name", "组合名称", 260), ("desc", "用途说明", 520), ("need", "必填项", 180)):
        sc_tv.heading(c, text=lab); sc_tv.column(c, width=w, anchor="w")
    sc_sb = ttk.Scrollbar(scene_wrap, orient="vertical", command=sc_tv.yview)
    sc_tv.configure(yscrollcommand=sc_sb.set); sc_tv.pack(side="left", fill="both", expand=True)
    sc_sb.pack(side="right", fill="y")
    wbtn = tk.Frame(p, bg=th.BG_CARD); wbtn.pack(fill="x", pady=(6, 0))
    btn_scene_new = ttk.Button(wbtn, text="＋ 用此模板新建通道", style="Accent.TButton", width=20)
    btn_scene_apply = ttk.Button(wbtn, text="套用到当前通道", width=16)
    btn_scene_all = ttk.Button(wbtn, text="查看全部组合", width=14)
    btn_scene_save = ttk.Button(wbtn, text="★ 保存当前通道为自定义场景", width=26)
    btn_scene_del = ttk.Button(wbtn, text="删除自定义场景", width=16)
    for b in (btn_scene_new, btn_scene_apply, btn_scene_save, btn_scene_del, btn_scene_all):
        b.pack(side="left", padx=6, pady=8)
    tk.Label(wbtn, text="提示：可把当前通道配置存成自定义场景；新建后到「输入中心」补齐必填项即可启动",
             bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).pack(side="left", padx=12)

    scene_ids = []
    def _custom_scenes():
        return list(store.get(PF.CUSTOM_SCENE_KEY, []) or [])

    def refresh_scenes(all_cat=False):
        scene_ids.clear(); sc_tv.delete(*sc_tv.get_children())
        cat = v_cat.get()
        show_all = all_cat or cat == "全部"
        for s in PF.all_scenes(_custom_scenes()):
            if not show_all and s["category"] != cat:
                continue
            need = ", ".join({"ip": "摄像头IP", "user": "用户名", "pwd": "密码",
                              "rtmp_url": "RTMP地址", "srt_url": "SRT地址", "url": "拉流URL",
                              "vdevice": "采集设备", "ndi_device": "NDI源"}.get(x, x)
                             for x in (s.get("required") or [])) or "无（可直接启动）"
            sc_tv.insert("", "end", values=(s["name"], s.get("desc", ""), need))
            scene_ids.append(s["id"])

    def chosen_scene():
        sel = sc_tv.selection()
        if not sel:
            return None
        idx = sc_tv.index(sel[0])
        return PF.get_scene(scene_ids[idx], _custom_scenes()) if 0 <= idx < len(scene_ids) else None

    def on_scene_save():
        """把当前通道的完整配置保存为可复用自定义场景（v7.4）。"""
        ch = current()
        if not ch:
            messagebox.showinfo("提示", "请先选择通道"); return
        name = simpledialog.askstring("保存自定义场景", "场景名称：",
                                      initialvalue=ch.cfg.get("name", "") or "我的场景")
        if not name:
            return
        cfg = dict(ch.cfg)
        sid = "custom_%d" % int(time.time())
        sc = PF.make_custom_scene(sid, name.strip(), "来自通道 %s 的自定义配置" %
                                  ch.control_info()["key"], cfg)
        customs = [x for x in _custom_scenes() if x.get("name") != name.strip()]
        customs.append(sc)
        store.set(PF.CUSTOM_SCENE_KEY, customs)
        srv.save_state()
        v_cat.set("自定义")
        refresh_scenes()
        log("[向导] 已保存自定义场景「%s」" % name.strip())
        messagebox.showinfo("完成", "已保存自定义场景「%s」。\n已切到「自定义」分类，可查看并套用。" % name.strip())

    def on_scene_del():
        s = chosen_scene()
        if not s or not str(s.get("id", "")).startswith("custom_"):
            messagebox.showinfo("提示", "请先选择一个自定义场景（内置场景不可删除）"); return
        if not messagebox.askyesno("确认", "删除自定义场景「%s」？" % s.get("name")):
            return
        customs = [x for x in _custom_scenes() if x.get("id") != s.get("id")]
        store.set(PF.CUSTOM_SCENE_KEY, customs)
        refresh_scenes(True)
        try:
            srv.save_state()
        except Exception:
            pass
        log("[向导] 已删除自定义场景「%s」" % s.get("name"))

    def on_scene_new():
        s = chosen_scene()
        if not s:
            messagebox.showinfo("提示", "请先选择一个组合模板"); return
        idx = len(srv.channels) + 1
        base = srv.default_channel(idx)
        cfg = PF.apply_scene(s["id"], base, idx, scene=s, extra=_custom_scenes())
        cfg["name"] = s["name"]
        ok, err = srv.add_channel(cfg, auto_start=False)
        if not ok:
            messagebox.showerror("错误", err); return
        state["index"] = len(srv.channels) - 1
        fill_cfg(cfg); refresh_channels()
        missing = PF.scene_missing_fields(s["id"], cfg) if not str(s.get("id", "")).startswith("custom_") else []
        log("[向导] 已按「%s」新建 %s" % (s["name"], cfg["app"] + "/" + cfg["stream"]))
        if missing:
            messagebox.showinfo("还差一步", "请到「输入采集」补齐：\n  " + "、".join(missing) + "\n\n" + s["tips"])
            show_page("input_center", tab="input")
        else:
            messagebox.showinfo("完成", "配置已就绪：%s\n\n%s\n\n点「▶ 启动」即可发流。" % (s["name"], s["tips"]))

    def on_scene_apply():
        ch = current(); s = chosen_scene()
        if not ch or not s:
            messagebox.showinfo("提示", "请先选择通道和组合模板"); return
        cfg = PF.apply_scene(s["id"], ch.cfg, int(ch.cfg.get("index", 1) or 1), scene=s, extra=_custom_scenes())
        cfg["name"] = s["name"]
        ch.set_cfg(cfg, apply_now=False); srv.mark_dirty()
        fill_cfg(ch.cfg); refresh_channels()
        log("[向导] 当前通道已套用「%s」" % s["name"])

    v_cat.trace_add("write", lambda *_: guard(refresh_scenes)())

    # ================================================================ 页 7：输入采集（复用 v6）
    p = pages["input"]
    # v7.3：输入源由「六类」归并为「四大类 + 具体方式」，大幅降低选择难度
    src_card = th.card(p, "① 输入源归类（四大类 → 选具体方式，只显示相关参数）")
    src_card.pack(fill="x", padx=4, pady=4)
    v_method = tk.StringVar(value="测试源")
    state["method_var"] = v_method
    state["method_cbs"] = []
    _label_of_type = {k: l for k, l, _d in SRC_LABELS}

    def method_labels(gk):
        return [_label_of_type.get(t, t) for t in SRC_GROUP_MEMBERS.get(gk, ["test"])]

    def on_group_pick(gk):
        members = SRC_GROUP_MEMBERS.get(gk, ["test"])
        if V["source"].get() not in members:
            V["source"].set(members[0])   # 触发 source trace → sync_source_ui
        else:
            guard(sync_source_ui)()

    def on_method_pick(*_):
        gk = V["src_group"].get()
        members = SRC_GROUP_MEMBERS.get(gk, ["test"])
        labels = method_labels(gk)
        idx = labels.index(v_method.get()) if v_method.get() in labels else 0
        V["source"].set(members[min(idx, len(members) - 1)])

    for i, (gk, glab, _dt, _gdesc) in enumerate(SRC_GROUPS):
        tk.Radiobutton(src_card, text=glab, variable=V["src_group"], value=gk,
                       bg=th.BG_CARD, fg=th.FG, selectcolor=th.BG_ELEV,
                       activebackground=th.BG_CARD, font=th.UI_FONT,
                       command=lambda gg=gk: guard(lambda: on_group_pick(gg))()
                       ).grid(row=0, column=i, sticky="w", padx=8, pady=4)
    tk.Label(src_card, text="具体方式", bg=th.BG_CARD, fg=th.FG_MUTED,
             font=th.UI_FONT).grid(row=1, column=0, sticky="w", padx=8, pady=4)
    cb_method = ttk.Combobox(src_card, textvariable=v_method, values=[], width=18, state="readonly")
    cb_method.grid(row=1, column=1, sticky="w", padx=4, pady=4)
    cb_method.bind("<<ComboboxSelected>>", lambda e: guard(on_method_pick)())
    state["method_cbs"].append(cb_method)
    lbl_src_desc = tk.Label(src_card, text="", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT)
    lbl_src_desc.grid(row=2, column=0, columnspan=6, sticky="w", padx=10, pady=(0, 6))

    # ---- v7 新增：通道直选源（一步把来源池来源设为当前通道的活动源）----
    # 采集方式决定「没有绑定来源时」通道自身的输入；
    # 绑定来源后引擎优先用来源池具体来源（cfg.active_source），二者不再需要来回切换理解。
    bind_card = th.card(p, "★ 通道直选源（选来源 → 一键设为该通道源；下方高级项仅做主备/切换）")
    bind_card.pack(fill="x", padx=4, pady=4)
    tk.Label(bind_card, text="当前通道", bg=th.BG_CARD, fg=th.FG_MUTED,
             font=th.UI_FONT).grid(row=0, column=0, sticky="w", padx=6, pady=3)
    lbl_bind_ch = tk.Label(bind_card, text="未选择", bg=th.BG_CARD, fg=th.CYAN,
                           font=th.UI_FONT_B, anchor="w")
    lbl_bind_ch.grid(row=0, column=1, columnspan=5, sticky="w", pady=3)
    tk.Label(bind_card, text="来源池", bg=th.BG_CARD, fg=th.FG_MUTED,
             font=th.UI_FONT).grid(row=1, column=0, sticky="w", padx=6, pady=3)
    v_bind_src = tk.StringVar()
    cb_bind_src = ttk.Combobox(bind_card, textvariable=v_bind_src, width=48, state="readonly")
    cb_bind_src.grid(row=1, column=1, columnspan=3, sticky="w", padx=4, pady=3)
    btn_bind_refresh = ttk.Button(bind_card, text="刷新来源", width=10)
    btn_bind_refresh.grid(row=1, column=4, sticky="w", padx=4, pady=3)
    btn_bind_direct = ttk.Button(bind_card, text="★ 一键直选为通道源", width=20, style="Accent.TButton")
    btn_bind_direct.grid(row=1, column=5, sticky="w", padx=4, pady=3)
    btn_bind_primary = ttk.Button(bind_card, text="绑为主源", width=11)
    btn_bind_backup = ttk.Button(bind_card, text="绑为备源", width=11)
    btn_bind_active = ttk.Button(bind_card, text="设为活动源", width=12)
    btn_bind_failover = ttk.Button(bind_card, text="主备切换", width=11)
    btn_bind_unbind = ttk.Button(bind_card, text="从通道解绑", width=12, style="Danger.TButton")
    for _ci, _b in enumerate((btn_bind_primary, btn_bind_backup, btn_bind_active,
                              btn_bind_failover, btn_bind_unbind)):
        _b.grid(row=2, column=_ci, sticky="w", padx=4, pady=(2, 6))
    tk.Label(bind_card, text="已绑定", bg=th.BG_CARD, fg=th.FG_MUTED,
             font=th.UI_FONT).grid(row=3, column=0, sticky="nw", padx=6, pady=3)
    lbl_bind_list = tk.Label(bind_card, text="（未选择通道）", bg=th.BG_CARD, fg=th.FG,
                             font=th.MONO_SM, anchor="w", justify="left", wraplength=980)
    lbl_bind_list.grid(row=3, column=1, columnspan=5, sticky="w", pady=3)

    bind_src_ids = []  # 与下拉框显示项一一对应的来源 id

    def refresh_bind_sources():
        items = srv.sources.to_list()
        bind_src_ids[:] = [str(s.get("id", "")) for s in items]
        labels = ["%s · %s · %s" % (s.get("id", ""), s.get("name", ""),
                                   TYPE_CN.get(s.get("type", ""), s.get("type", "")))
                  for s in items]
        cb_bind_src.config(values=labels)
        oc_cb = state.get("oc_bind_cb")  # v7.1：同步「通道设置」页的来源下拉
        if oc_cb is not None:
            oc_cb.config(values=labels)
        cur = v_bind_src.get()
        v_bind_src.set(cur if cur in labels else (labels[0] if labels else ""))

    def selected_bind_src():
        labels = list(cb_bind_src.cget("values"))
        val = v_bind_src.get()
        if not val or val not in labels:
            return None
        i = labels.index(val)
        return bind_src_ids[i] if 0 <= i < len(bind_src_ids) else None

    def bound_summary(key):
        if not key:
            return "（未选择通道）"
        edges = srv.matrix.edges_for_channel(key)
        if not edges:
            return "（当前通道未绑定任何来源；可在「转发矩阵」页点选绑定）"
        parts = []
        for e in edges:
            role = "主" if e.get("role") == "primary" else "备"
            mark = "★活动" if e.get("active") else ""
            parts.append("%s [%s%s]" % (e.get("src", "?"), role, ("/" + mark) if mark else ""))
        ch = srv.channel_by_key(key)
        active = (ch.cfg.get("active_source", "") if ch else "") or ""
        return "   ".join(parts) + ("    活动源 = %s" % active if active else "")

    def refresh_binding_ui():
        """fill_cfg / 通道切换 / 绑定操作后同步来源绑定状态显示。"""
        ch = current()
        key = ch.control_info()["key"] if ch else ""
        lbl_bind_ch.config(text=key or "未选择")
        summary = bound_summary(key)
        lbl_bind_list.config(text=summary)
        oc_lbl = state.get("oc_bind_label")  # v7.1：同步「通道设置」页的已绑定摘要
        if oc_lbl is not None:
            oc_lbl.config(text=summary)

    def _binding_commit(label, key, detail):
        srv.mark_dirty()
        try:
            srv.save_state()
        except Exception:
            pass
        refresh_binding_ui()
        refresh_matrix_data()
        if "topo" in active_pages():
            refresh_topo()
        log("[来源绑定] %s %s：%s" % (label, key, detail))

    def bind_to_channel(role):
        ch = current()
        if not ch:
            return messagebox.showinfo("提示", "请先选择通道")
        sid = selected_bind_src()
        if not sid:
            return messagebox.showinfo("提示", "请先在来源池下拉框选择一个来源")
        key = ch.control_info()["key"]
        srv.matrix.bind(sid, key, role)
        _binding_commit("绑为%s" % ("主源" if role == "primary" else "备源"), key, sid)

    def unbind_from_channel():
        ch = current()
        if not ch:
            return messagebox.showinfo("提示", "请先选择通道")
        sid = selected_bind_src()
        if not sid:
            return messagebox.showinfo("提示", "请先在来源池下拉框选择一个来源")
        key = ch.control_info()["key"]
        srv.matrix.unbind(sid, key)
        _binding_commit("解绑", key, sid)

    def set_active_on_channel():
        ch = current()
        if not ch:
            return messagebox.showinfo("提示", "请先选择通道")
        sid = selected_bind_src()
        if not sid:
            return messagebox.showinfo("提示", "请先在来源池下拉框选择一个来源")
        key = ch.control_info()["key"]
        srv.matrix.set_active(key, sid)
        _binding_commit("设为活动源", key, sid)

    def failover_on_channel():
        ch = current()
        if not ch:
            return messagebox.showinfo("提示", "请先选择通道")
        key = ch.control_info()["key"]
        nxt = srv.matrix.failover(key)
        _binding_commit("主备切换", key, nxt or "无可切换备源")

    def direct_select_source():
        """通道直选源：选中来源 → 一步设为主源且激活（引擎立即用该来源输入）。"""
        ch = current()
        if not ch:
            return messagebox.showinfo("提示", "请先选择通道")
        sid = selected_bind_src()
        if not sid:
            return messagebox.showinfo("提示", "请先在来源池下拉框选择一个来源")
        key = ch.control_info()["key"]
        srv.matrix.set_active(key, sid)   # 一步完成：绑定 primary + active
        _binding_commit("直选源", key, sid)
        if ch.cfg.get("active_source") and ch.control_info().get("running"):
            log("[直选源] %s ← %s（运行中的通道需重启后生效，可点「↻ 重启」）" % (key, sid))

    id_card = th.card(p, "流标识（创建后如需改名请用「通道控制 → 重命名流ID」）")
    id_card.pack(fill="x", padx=4, pady=4)
    entry(id_card, 0, 0, "app", V["app"], 12, readonly=True)
    entry(id_card, 0, 2, "stream 流ID", V["stream"], 14, readonly=True)
    entry(id_card, 0, 4, "通道备注名", V["name"], 22)

    par = th.card(p, "② 输入参数")
    par.pack(fill="both", expand=True, padx=4, pady=4)
    rows = {}
    def row(key, label, var, r, width=34, widget="entry", values=()):
        lab = tk.Label(par, text=label, bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT)
        if widget == "combo":
            wdg = ttk.Combobox(par, textvariable=var, values=list(values), width=width, state="normal")
        elif widget == "readonly":
            wdg = ttk.Combobox(par, textvariable=var, values=list(values), width=width, state="readonly")
        else:
            wdg = tk.Entry(par, textvariable=var, width=width, bg=th.BG_ELEV, fg=th.FG,
                           relief="flat", insertbackground=th.CYAN)
        rows[key] = (lab, wdg, r)
        return wdg

    brand_keys = list(camera_presets.PRESETS.keys())
    brand_labels = [camera_presets.PRESETS[k]["name"] for k in brand_keys]
    cb_vdevice = row("vdevice", "采集卡/摄像头 (DirectShow)", V["vdevice"], 2, 40, "combo")
    btn_enum_vdev = ttk.Button(par, text="⌕ 枚举设备", width=12,
                               command=guard(lambda: enum_devices_into(cb_vdevice, V["vdevice"]), "枚举采集卡失败"))
    cb_mic = row("mic", "麦克风 / 音频输入", V["mic"], 3, 40, "combo")
    row("url", "拉流 URL (rtmp/rtsp/http/udp/srt/m3u8)", V["url"], 4, 52)
    cb_brand = row("brand", "摄像头品牌", V["brand"], 5, 30, "readonly", brand_keys)
    row("ip", "摄像头 IP", V["ip"], 6, 22)
    row("user", "用户名", V["user"], 6, 16)
    row("pwd", "密码（特殊字符自动编码）", V["pwd"], 7, 22)
    row("rtsp_port", "RTSP 端口", V["rtsp_port"], 7, 10)
    row("chn", "通道号", V["chn"], 8, 8)
    row("stream_type", "码流 main/sub", V["stream_type"], 8, 10, "readonly", ("main", "sub"))
    cb_camurl = row("camera_url", "完整 RTSP URL（留空自动生成）", V["camera_url"], 9, 52)
    cb_ndi = row("ndi_device", "NDI 源 / NDI Webcam 设备", V["ndi_device"], 10, 40, "combo")
    cb_ndia = row("ndi_audio", "NDI 音频（可选）", V["ndi_audio"], 11, 40, "combo")
    cb_mode = row("screen_mode", "屏幕模式", V["screen_mode"], 12, 18, "readonly",
                  ("desktop", "window", "region"))
    row("screen_region", "区域 x,y,w,h", V["screen_region"], 12, 22)
    btn_region = ttk.Button(par, text="▣ 拖拽框选区域", width=16,
                            command=guard(start_region_select, "拖拽框选失败"))
    row("window_title", "窗口标题（window 模式）", V["window_title"], 13, 30)
    cb_scraudio = row("screen_audio", "屏幕音频（none=静音）", V["screen_audio"], 13, 26, "combo")
    lbl_camurl = tk.Label(par, text="", bg=th.BG_CARD, fg=th.GREEN, font=th.MONO_SM, anchor="w")
    lbl_camurl.grid(row=14, column=1, columnspan=4, sticky="w", padx=6, pady=6)

    tools = tk.Frame(p, bg=th.BG_CARD); tools.pack(fill="x", padx=4, pady=(4, 0))
    btn_probe_devices = ttk.Button(tools, text="⌕ 自动探测并回填设备", style="Accent.TButton", width=20)
    btn_cam_gen = ttk.Button(tools, text="生成摄像头 URL", width=15)
    btn_cam_test = ttk.Button(tools, text="探测摄像头连通性", width=16)
    btn_ndi_scan = ttk.Button(tools, text="扫描 NDI 源", width=13)
    for b in (btn_probe_devices, btn_cam_gen, btn_cam_test, btn_ndi_scan):
        b.pack(side="left", padx=4, pady=8)

    SRC_ROWS = {
        "test": [], "capture": ["vdevice", "mic"],
        "screen": ["screen_mode", "screen_region", "window_title", "screen_audio"],
        "camera": ["brand", "ip", "user", "pwd", "rtsp_port", "chn", "stream_type", "camera_url"],
        "ndi": ["ndi_device", "ndi_audio"], "url": ["url"],
    }
    def sync_source_ui(*_):
        s = V["source"].get()
        # v7.3：由具体类型反推大类，并同步「具体方式」下拉（两页共享同一变量）
        gk = SRC_GROUP_OF.get(s, "builtin")
        if not state.get("loading") and V["src_group"].get() != gk:
            V["src_group"].set(gk)
        members = SRC_GROUP_MEMBERS.get(gk, ["test"])
        labels = method_labels(gk)
        for _cb in state.get("method_cbs", []):
            _cb.config(values=labels)
        _mv = state.get("method_var")
        if _mv is not None:
            want = labels[members.index(s)] if s in members else (labels[0] if labels else "")
            if _mv.get() != want:
                _mv.set(want)
        show = set(SRC_ROWS.get(s, []))
        for key, (lab, wdg, _r) in rows.items():
            if key in show:
                col = 0 if key not in ("user", "pwd", "rtsp_port", "stream_type", "screen_region", "screen_audio") else 2
                lab.grid(row=rows[key][2], column=col, sticky="w", padx=6, pady=3)
                wdg.grid(row=rows[key][2], column=col + 1, sticky="w", padx=4, pady=3)
            else:
                lab.grid_forget(); wdg.grid_forget()
        # 采集卡枚举 / 屏幕框选按钮随对应输入行显隐
        if "vdevice" in show:
            btn_enum_vdev.grid(row=rows["vdevice"][2], column=2, sticky="w", padx=4, pady=3)
        else:
            btn_enum_vdev.grid_forget()
        if "screen_region" in show:
            btn_region.grid(row=rows["screen_region"][2], column=4, sticky="w", padx=4, pady=3)
        else:
            btn_region.grid_forget()
        for k, _l, desc in SRC_LABELS:
            if k == s:
                lbl_src_desc.config(text="　" + desc)
                break
        update_camurl()
    V["source"].trace_add("write", lambda *_: guard(sync_source_ui)())

    def brand_key():
        b = V["brand"].get()
        return b if b in camera_presets.PRESETS else (brand_keys[brand_labels.index(b)] if b in brand_labels else "hikvision")

    def build_cam_url():
        try:
            return camera_presets.build_url(brand=brand_key(), ip=V["ip"].get().strip(),
                user=V["user"].get(), pwd=V["pwd"].get(), port=int(V["rtsp_port"].get() or 554),
                channel=int(V["chn"].get() or 1), stream=V["stream_type"].get(),
                use_ipc=V["use_ipc"].get())
        except Exception as e:
            return "ERR: " + str(e)

    def update_camurl(*_):
        if state["loading"]:
            return
        u = build_cam_url()
        safe = u.replace(V["pwd"].get(), "***") if V["pwd"].get() else u
        lbl_camurl.config(text="自动生成 → " + safe[:150])
    for k in ("ip", "user", "pwd", "rtsp_port", "chn", "stream_type", "brand"):
        V[k].trace_add("write", lambda *_: guard(update_camurl)())

    # ================================================================ 页 8：输出分发（复用 v6）
    p = pages["output"]
    hint = th.card(p, "输出按协议族分组：勾选即启用；一次编码，所有协议共享同一路流")
    hint.pack(fill="x", padx=4, pady=4)
    tk.Label(hint, text="组播/单播=IPTV低延迟  ·  HTTP-FLV/HLS=播放器网页  ·  RTMP/SRT=转推外部平台  ·  NDI=导播生态  ·  录制=留档",
             bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).pack(anchor="w", padx=8, pady=4)
    out_scroll = tk.Frame(p, bg=th.BG); out_scroll.pack(fill="both", expand=True)
    for _gi, (gname, items) in enumerate(OUT_GROUPS):
        g = th.card(out_scroll, gname); g.pack(fill="x", padx=4, pady=4)
        for i, (k, label, fmt, params) in enumerate(items):
            tk.Checkbutton(g, text=label, variable=V["out_" + k], bg=th.BG_CARD, fg=th.FG,
                           selectcolor=th.BG_ELEV, activebackground=th.BG_CARD,
                           font=th.UI_FONT_B).grid(row=i * 2, column=0, sticky="w", padx=8, pady=(6, 0))
            tk.Label(g, text="格式: %s    参数: %s" % (fmt, params), bg=th.BG_CARD,
                     fg=th.FG_MUTED, font=th.MONO_SM).grid(row=i * 2, column=1, columnspan=4, sticky="w", padx=6)
    net = th.card(out_scroll, "UDP 网络参数 / 推流目标 / NDI / 录制")
    net.pack(fill="x", padx=4, pady=4)
    entry(net, 0, 0, "组播组", V["group"], 18)
    entry(net, 0, 2, "组播端口", V["port"], 10)
    entry(net, 1, 0, "单播目标（IP:端口，逗号分隔）", V["unicast"], 34)
    entry(net, 1, 2, "TTL", V["ttl"], 8)
    entry(net, 2, 0, "网卡 IP", V["iface"], 20)
    entry(net, 2, 2, "独立服务端口 (0=自动)", V["service_port"], 10)
    entry(net, 3, 0, "RTMP 推流地址", V["rtmp_url"], 44)
    entry(net, 4, 0, "SRT 推流地址", V["srt_url"], 44)
    entry(net, 5, 0, "NDI 源名称", V["ndi_name"], 26)
    entry(net, 5, 2, "录制文件 .ts", V["record_path"], 30)
    prof = th.card(out_scroll, "协议预设库（保存常用推流目标，随时套用）")
    prof.pack(fill="x", padx=4, pady=4)
    cb_prof = combo(prof, 0, 0, "预设", V["profile_name"], srv.profile_lib.names(), 24)
    btn_prof_apply = ttk.Button(prof, text="套用到当前通道", width=16); btn_prof_apply.grid(row=0, column=2, padx=6)
    btn_prof_save = ttk.Button(prof, text="保存当前为预设", width=16); btn_prof_save.grid(row=0, column=3, padx=6)
    btn_prof_del = ttk.Button(prof, text="删除预设", width=12); btn_prof_del.grid(row=0, column=4, padx=6)

    # ================================================================ 页 9：编码画质（复用 v6）
    p = pages["encode"]
    enc = th.card(p, "编码参数（所有输出协议共享一次编码）")
    enc.pack(fill="x", padx=4, pady=4)
    entry(enc, 0, 0, "宽", V["width"], 10); entry(enc, 0, 2, "高", V["height"], 10)
    entry(enc, 0, 4, "帧率 fps", V["fps"], 10)
    entry(enc, 1, 0, "视频码率 kbps", V["vbitrate"], 12)
    combo(enc, 1, 2, "编码器", V["vcodec"], ("libx264", "h264_nvenc", "h264_qsv"), 18)
    entry(enc, 1, 4, "时长秒 (0=持续)", V["seconds"], 12)
    pre = th.card(p, "画质预设（一键填入分辨率 / 帧率 / 码率）")
    pre.pack(fill="x", padx=4, pady=4)
    PRESETS_Q = [("流畅 480p", 640, 480, 15, 600), ("标清 720p25", 1280, 720, 25, 2000),
                 ("高清 720p30", 1280, 720, 30, 3000), ("全高清 1080p30", 1920, 1080, 30, 4500),
                 ("监控低带宽", 704, 576, 15, 800)]
    for i, (n, w, h, f, b) in enumerate(PRESETS_Q):
        ttk.Button(pre, text=n, width=16,
                   command=lambda w=w, h=h, f=f, b=b: guard(lambda: (
                       V["width"].set(w), V["height"].set(h), V["fps"].set(f), V["vbitrate"].set(b),
                       log("[画质] 已套用 %dx%d@%d %dkbps" % (w, h, f, b))))()
                   ).grid(row=i // 3, column=i % 3, padx=6, pady=6)
    tk.Checkbutton(p, text="启用通道看门狗（编码意外退出自动重连 3 次）", variable=V["watchdog"],
                   bg=th.BG, fg=th.FG, selectcolor=th.BG_ELEV, font=th.UI_FONT).pack(anchor="w", padx=10, pady=8)
    btn_apply_restart = ttk.Button(p, text="应用当前配置并重启本通道", style="Accent.TButton", width=24)
    btn_apply_restart.pack(anchor="w", padx=10)

    # ================================================================ 页 10：地址与格式（复用 v6）
    p = pages["address"]
    ab_top = tk.Frame(p, bg=th.BG_CARD); ab_top.pack(fill="x", pady=(0, 6))
    tk.Label(ab_top, text="本通道地址簿：取流地址 / 推流目标 / 现成播放器命令",
             bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT_B).pack(side="left", padx=10, pady=8)
    btn_ab_refresh = ttk.Button(ab_top, text="刷新地址簿", width=12); btn_ab_refresh.pack(side="right", padx=4)
    btn_ab_copy = ttk.Button(ab_top, text="复制全部", width=10); btn_ab_copy.pack(side="right", padx=4)
    ab_text = th.stat_text(p, height=16); ab_text.pack(fill="both", expand=True, padx=4)
    fmt_bar = tk.Frame(p, bg=th.BG_CARD); fmt_bar.pack(fill="x", pady=(6, 0))
    tk.Label(fmt_bar, text="完整推流/取流格式规范手册（含全部厂商 RTSP URL 格式与命令）",
             bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT_B).pack(side="left", padx=10, pady=8)
    btn_fmt_copy = ttk.Button(fmt_bar, text="复制手册", width=10); btn_fmt_copy.pack(side="right", padx=4)
    btn_fmt_export = ttk.Button(fmt_bar, text="导出手册 .txt", width=14); btn_fmt_export.pack(side="right", padx=4)
    fmt_text = th.stat_text(p, height=12); fmt_text.pack(fill="both", expand=True, padx=4, pady=(0, 4))
    fmt_text.insert("1.0", FMT.reference_text())

    def update_addr(*_):
        ch = current()
        if not ch:
            return
        try:
            ab = FMT.describe_channel(ch.cfg, srv.http_ip(), int(v_http.get() or srv.http_port))
            L = ["AI-VOX3 通道地址簿  %s    （服务器 %s:%s）" % (ab["key"], srv.http_ip(), v_http.get()),
                 "=" * 76, "", "【输入】", "  源类型: %s   地址/设备: %s" % (ab["input"]["source"], ab["input"]["url"] or ab["input"]["device"] or "内置测试源"),
                 "", "【输出协议】  " + ", ".join(ab["outputs"]), "",
                 "【编码格式】  %s | %s | %s" % (ab["format"]["container"], ab["format"]["video"], ab["format"]["audio"]),
                 "", "【取流地址（别人来拉）】"]
            for k, v in ab["pull"].items():
                L.append("  %-16s %s" % (k, v))
            L += ["", "【推送/分发目标（本服务器主动输出）】"]
            for k, v in ab["push"].items():
                L.append("  %-16s %s" % (k, v))
            L += ["", "【现成命令（复制即可用）】"]
            for k, v in ab["commands"].items():
                L.append("  %-14s %s" % (k, v))
            L += ["", "【REST API】"]
            for k, v in ab["rest_api"].items():
                L.append("  %-16s %s" % (k, v))
            txt2 = "\n".join(L)
            ab_text.delete("1.0", "end"); ab_text.insert("1.0", txt2)
        except Exception as e:
            log("[地址簿] 生成失败: " + str(e))

    # ================================================================ 页 11：自动探测（复用 v6）
    p = pages["probe"]
    ptop = tk.Frame(p, bg=th.BG_CARD); ptop.pack(fill="x", pady=(0, 6))
    tk.Label(ptop, text="自动探测本机能力：ffmpeg / 编码器 / 采集设备 / 声卡 / NDI / 网卡 / 端口 / 协议可用性",
             bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT_B).pack(side="left", padx=10, pady=8)
    btn_probe_run = ttk.Button(ptop, text="⌕ 立即全量探测", style="Accent.TButton", width=16)
    btn_probe_run.pack(side="right", padx=4)
    btn_probe_fill = ttk.Button(ptop, text="回填到当前通道", width=16); btn_probe_fill.pack(side="right", padx=4)
    pv = tk.PanedWindow(p, orient="horizontal", bg=th.BG, sashwidth=4)
    pv.pack(fill="both", expand=True)
    pr_left = tk.Frame(pv, bg=th.BG); pr_right = tk.Frame(pv, bg=th.BG)
    pv.add(pr_left, width=520); pv.add(pr_right)
    probe_text = th.stat_text(pr_left, height=24); probe_text.pack(fill="both", expand=True, padx=4, pady=4)
    pm = ttk.Treeview(pr_right, columns=("k", "g", "ok", "need", "note"), show="headings", height=20)
    for c, lab, w in (("k", "协议/功能", 130), ("g", "分类", 60), ("ok", "可用", 60),
                      ("need", "依赖", 210), ("note", "说明", 180)):
        pm.heading(c, text=lab); pm.column(c, width=w, anchor="w")
    pm.pack(fill="both", expand=True, padx=4, pady=4)

    def apply_probe(r):
        state["probe"] = r
        ff = r["ffmpeg"]
        lines = ["探测时间  " + r["time"], "",
                 "ffmpeg    " + (ff["path"] or "未找到"),
                 "版本      " + ff["version"],
                 "编码器    " + ", ".join([e for e in ("libx264", "h264_nvenc", "h264_qsv") if e in ff["encoders"]]),
                 "", "── DirectShow 视频输入 (%d) ──" % len(ff.get("video_devices", []))]
        lines += ["   " + x for x in ff.get("video_devices", [])]
        lines += ["", "── DirectShow 音频输入 (%d) ──" % len(ff.get("audio_devices", []))]
        lines += ["   " + x for x in ff.get("audio_devices", [])[:25]]
        lines += ["", "── MMDevice 端点 ──",
                  "   输入端点 %d / 输出端点 %d" % (len(r["endpoints"]["input"]), len(r["endpoints"]["output"])),
                  "", "── NDI ──",
                  "   Runtime: %s  版本: %s" % ("已安装" if r["ndi"]["runtime"] else "未安装", r["ndi"].get("version", "")),
                  "   网络 NDI 源 (%d): %s" % (len(r["ndi"].get("sources", [])), ", ".join(r["ndi"].get("sources", [])) or "无"),
                  "", "── 网络 ──",
                  "   网卡 IPv4: " + ", ".join(r["network"]["ipv4"]),
                  "   推荐网卡: " + r["network"]["recommended_iface"],
                  "   端口状态: " + "  ".join("%s:%s" % (k, v) for k, v in r["network"]["ports"].items()),
                  "   可用 UDP 端口: " + ", ".join(str(x) for x in r["network"]["free_udp_ports"]),
                  "", "── 问题清单 ──"]
        lines += ["   ⚠ " + x for x in r["issues"]] or ["   无，全部能力可用"]
        probe_text.delete("1.0", "end"); probe_text.insert("1.0", "\n".join(lines))
        pm.delete(*pm.get_children())
        for k, v in r["protocols"].items():
            pm.insert("", "end", values=(k, v["group"], "✔" if v["available"] else "✘",
                                         v["require"], v["note"]))
        vids = ff.get("video_devices", []) or []
        auds = ff.get("audio_devices", []) or []
        ndis = list(r["ndi"].get("sources", [])) + [x for x in vids if "NDI" in x]
        cb_vdevice.config(values=vids); cb_mic.config(values=auds)
        cb_ndi.config(values=ndis); cb_ndia.config(values=auds)
        cb_scraudio.config(values=["none"] + auds)
        V["iface"].set(r["network"]["recommended_iface"])
        V["vcodec"].set("libx264" if "libx264" in ff["encoders"] else
                        ("h264_nvenc" if "h264_nvenc" in ff["encoders"] else V["vcodec"].get()))
        log("[探测] 完成：视频设备 %d / 音频设备 %d / NDI源 %d / 不可用协议 %d" %
            (len(vids), len(auds), len(ndis), len(r["missing"])))

    def run_probe():
        log("[探测] 正在扫描本机能力…")
        def worker():
            try:
                r = AD.probe_all(ndi_wait=1.0)
                root.after(0, guard(lambda: apply_probe(r), "探测结果刷新失败"))
            except Exception as e:
                root.after(0, lambda: log("[探测] 失败: " + str(e)))
        threading.Thread(target=worker, daemon=True).start()

    # ================================================================ 页 12：系统设置（复用 v6）
    p = pages["settings"]
    st = th.card(p, "服务器 / 配置持久化 / 双管理")
    st.pack(fill="x", padx=4, pady=4)
    tk.Label(st, text="HTTP 端口（重启服务器生效）", bg=th.BG_CARD, fg=th.FG_MUTED,
             font=th.UI_FONT).grid(row=0, column=0, sticky="w", padx=8, pady=5)
    tk.Entry(st, textvariable=v_http, width=10, bg=th.BG_ELEV, fg=th.FG, relief="flat").grid(row=0, column=1, sticky="w")
    entry(st, 1, 0, "WebHook POST 地址", V["hook_url"], 40)
    opts = [("启动时自动启动服务器", "auto_start_server"), ("启动时恢复上次全部通道配置", "auto_restore"),
            ("恢复后自动启动全部已启用通道", "auto_start_channels"),
            ("配置改动自动保存（防抖落盘）", "auto_save")]
    for i, (lab, key) in enumerate(opts):
        tk.Checkbutton(st, text=lab, variable=V[key], bg=th.BG_CARD, fg=th.FG,
                       selectcolor=th.BG_ELEV, activebackground=th.BG_CARD,
                       font=th.UI_FONT).grid(row=2 + i // 2, column=i % 2 * 2, columnspan=2,
                                            sticky="w", padx=8, pady=4)
    sbtn = tk.Frame(p, bg=th.BG_CARD); sbtn.pack(fill="x", padx=4, pady=6)
    btn_cfg_export = ttk.Button(sbtn, text="导出配置", width=12); btn_cfg_export.pack(side="left", padx=6, pady=8)
    btn_cfg_import = ttk.Button(sbtn, text="导入配置", width=12); btn_cfg_import.pack(side="left", padx=6)
    btn_cfg_restore = ttk.Button(sbtn, text="从配置恢复通道", width=16); btn_cfg_restore.pack(side="left", padx=6)
    btn_cfg_open = ttk.Button(sbtn, text="打开配置目录", width=14); btn_cfg_open.pack(side="left", padx=6)
    tk.Label(sbtn, text=store.path, bg=th.BG_CARD, fg=th.FG_MUTED,
             font=th.MONO_SM).pack(side="left", padx=12)
    info = th.card(p, "说明")
    info.pack(fill="both", expand=True, padx=4, pady=4)
    tk.Label(info, text=(
        "· v7 配置保存在 ConfigStore，自动包含 channels / sources / matrix 三部分\n"
        "· WEB 管理页与软件端使用同一套 REST API、同一份配置，权限完全对等\n"
        "· 来源中心注册的来源可在转发矩阵中绑定到任意通道，并支持主备 / 级联\n"
        "· 通道独立服务可为单通道开独立 HTTP 端口，独立端口只能访问该通道的流与 API\n"
        "· 输入/输出/编码任何改动都会自动落盘；正在运行的通道需「重启」后生效\n"
        "· ffmpeg 未内置：运行交付目录里的「安装ffmpeg到本目录.bat」复制到程序目录\n"
        "· NDI 功能依赖 NDI 6 Tools Runtime；RTMP/SRT 推流需要外部服务端"),
        bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT, justify="left").pack(anchor="w", padx=10, pady=10)

    # ================================================================ 页 13：日志事件（复用 v6）
    p = pages["logs"]
    ev = th.card(p, "WebHook 事件（on_publish / on_play / on_stream_changed / on_flow_report …）")
    ev.pack(fill="both", expand=True, padx=4, pady=4)
    ev_text = th.stat_text(ev, height=20); ev_text.pack(fill="both", expand=True, padx=4, pady=4)
    ebtn = tk.Frame(p, bg=th.BG_CARD); ebtn.pack(fill="x", padx=4)
    btn_ev_refresh = ttk.Button(ebtn, text="刷新事件", width=12); btn_ev_refresh.pack(side="left", padx=6, pady=8)
    btn_log_clear = ttk.Button(ebtn, text="清空底部日志", width=14); btn_log_clear.pack(side="left", padx=6)

    def refresh_events():
        ev_text.delete("1.0", "end")
        for e in srv.hook.recent(60):
            ev_text.insert("end", json.dumps(e, ensure_ascii=False) + "\n")

    # ================================================================ v7.5：合并视图子选项卡
    # 容器在 pages 创建前已建好；这里只做「选中态 + pack 切换」，绝不重父化。
    state["sub_tab"] = {vk: MERGES[vk][0][0] for vk in MERGES}
    state["tab_buttons"] = tab_buttons
    state["pages"] = pages

    for _vk, _btns in tab_buttons.items():
        for _pg, _tb in _btns.items():
            _tb.config(command=lambda vv=_vk, pp=_pg: guard(
                lambda: (show_page(vv), select_subpage(vv, pp)))())

    def select_subpage(vk, pg):
        """显示合并视图中的指定功能页（只 pack/pack_forget，内容稳定渲染）。"""
        if vk not in MERGES or pg not in tab_buttons.get(vk, {}):
            return
        for _p, _l in MERGES[vk]:
            pages[_p].pack_forget()
        pages[pg].pack(fill="both", expand=True)
        state["sub_tab"][vk] = pg
        for _k, _b in tab_buttons[vk].items():
            _sel = (_k == pg)
            _b.config(bg=CAP_SEL_BG if _sel else CAP_BG,
                      fg=CAP_SEL_FG if _sel else th.CYAN,
                      font=th.UI_FONT_B if _sel else th.UI_FONT)
        _fn = page_refreshers.get(pg)
        if _fn:
            guard(_fn, "选项卡刷新失败")()

    # ================================================================ 页面切换（含胶囊选中态）
    # 统一的「子页 → 数据刷新」表：进入视图、切换选项卡都复用，保证任一功能打开即最新。
    page_refreshers = {
        "overview": refresh_stat_cards, "source": refresh_source_table,
        "matrix": refresh_matrix_data, "topo": refresh_topo, "channels": refresh_channels,
        "onecfg": lambda: state["refresh_onecfg"](), "address": update_addr,
        "logs": refresh_events, "probe": lambda: None,
    }

    def current_subpage():
        """当前真正显示的子页（用于精确刷新，不打扰未显示的页面）。"""
        vk = state["page"]
        if vk not in MERGES:
            vk = VIEW_OF.get(vk, vk)
        if vk in MERGES:
            return state["sub_tab"].get(vk, MERGES[vk][0][0])
        return state["page"]

    def show_page(key, tab=None):
        # key 可以是合并视图名，也可以是具体功能页名（导航一步直达 / 旧调用都走这里）
        vk = key if key in views else VIEW_OF.get(key)
        if vk not in views:
            return
        for f in views.values():
            f.pack_forget()
        views[vk].pack(fill="both", expand=True)
        # 若指定了子页（或由子页名间接进入），自动切到对应选项卡
        if vk in MERGES:
            want = tab or (key if key in VIEW_OF else None)
            if want not in tab_buttons.get(vk, {}):
                want = state["sub_tab"].get(vk, MERGES[vk][0][0])
            select_subpage(vk, want)
        for k, b in state["nav"].items():
            sel = (k == key or k == vk or VIEW_OF.get(key) == k)
            compact = getattr(b, "_compact", False)
            try:
                b.config(bg=CAP_SEL_BG if sel else CAP_BG,
                         fg=CAP_SEL_FG if sel else th.CYAN,
                         activebackground=NAV_EDGE)
                if not compact:
                    b.config(font=th.UI_FONT_B if sel else th.UI_FONT)
            except Exception:
                pass
        state["page"] = key
        # 刷新当前合并视图包含的全部子页数据（轻量，保证切过去即最新）
        for pg, _l in (MERGES.get(vk, [(vk, "")]) if vk in MERGES else [(vk, "")]):
            fn = page_refreshers.get(pg)
            if fn:
                guard(fn, "页面刷新失败")()

    def active_pages():
        """当前「实际显示」的子页集合（合并视图下只算选中的那个选项卡）。"""
        return {current_subpage()}

    # ================================================================ 通道操作（复用 v6）
    def select_channel(i):
        if i is None or i >= len(srv.channels):
            return
        state["index"] = i
        fill_cfg(srv.channels[i].cfg)
        refresh_channels()

    def on_select(_=None):
        # v7.4：从顶部通道选择器读取当前选择（去掉独立列表后统一入口）
        label = ch_pick_var.get()
        for i, c in enumerate(srv.channels):
            key = c.control_info()["key"]
            if label.endswith(key):
                guard(lambda: select_channel(i))()
                return

    def _next_channel_idx():
        """生成不重复的 stream 序号（ch2/ch3...），删通道后也不会撞名。"""
        used = {str(c.cfg.get("stream", "")) for c in srv.channels}
        idx = len(srv.channels) + 1
        while ("ch%d" % idx) in used:
            idx += 1
        return idx

    def add_channel(cfg=None):
        """新建通道（左侧 ＋ / 通道控制页「＋ 新建通道」共用同一逻辑）。"""
        idx = _next_channel_idx()
        if cfg is None:
            c = srv.default_channel(idx)
            try:
                c = PF.apply_scene(store.get("last_scene", "verify"), c, idx)
            except Exception:
                c = srv.default_channel(idx)
            # 确保 v7 字段齐全，旧场景模板也不会缺来源绑定结构
            c.setdefault("sources", [])
            c.setdefault("active_source", "")
            c.setdefault("failover", True)
            c.setdefault("relay_from", "")
            c.setdefault("stream", "ch%d" % idx)
        else:
            c = dict(cfg)
        ok, err = srv.add_channel(c, auto_start=False)
        if ok:
            state["index"] = len(srv.channels) - 1
            fill_cfg(c); refresh_channels(); refresh_matrix_data()
            log("[通道] 已新建 %s（当前共 %d 个通道）" %
                (c["app"] + "/" + c["stream"], len(srv.channels)))
        else:
            messagebox.showerror("错误", err)

    def copy_current():
        """基于当前通道 cfg 深拷贝出新通道（改 stream），并复制其矩阵来源绑定。"""
        import copy
        ch = current()
        if not ch:
            return messagebox.showinfo("提示", "请先选择通道")
        old_key = ch.control_info()["key"]
        edges = list(srv.matrix.edges_for_channel(old_key))
        active_src = ch.cfg.get("active_source", "") or ""
        idx = _next_channel_idx()
        cfg = copy.deepcopy(ch.cfg)
        cfg["stream"] = "ch%d" % idx
        cfg["name"] = (str(cfg.get("name", "") or "") + " 副本").strip()
        cfg.setdefault("sources", [])
        cfg.setdefault("active_source", "")
        cfg.setdefault("failover", True)
        cfg.setdefault("relay_from", "")
        ok, err = srv.add_channel(cfg, auto_start=False)
        if not ok:
            return messagebox.showerror("错误", err)
        state["index"] = len(srv.channels) - 1
        new_key = "%s/%s" % (cfg.get("app", "live"), cfg["stream"])
        # 复制矩阵边，保持 cfg.sources 与矩阵一致；活动源沿用原通道
        for e in edges:
            try:
                srv.matrix.bind(e.get("src"), new_key, e.get("role", "primary"))
            except Exception:
                pass
        if active_src:
            try:
                srv.matrix.set_active(new_key, active_src)
            except Exception:
                pass
        fill_cfg(cfg); refresh_channels(); refresh_matrix_data()
        log("[通道] 已复制 %s → %s" % (old_key, new_key))

    def del_current():
        """删除当前通道（左侧 － / 通道控制页「删除当前通道」共用）。"""
        ch = current()
        if not ch:
            return messagebox.showinfo("提示", "请先选择通道")
        key = ch.control_info()["key"]
        if not messagebox.askyesno("确认", "删除通道 %s ？\n将同时解除该通道在转发矩阵中的所有来源绑定。" % key):
            return
        # 先清理该通道在转发矩阵中的所有绑定边（edges_for_channel 的边键为 src）
        try:
            for edge in list(srv.matrix.edges_for_channel(key)):
                sid = edge.get("src") or edge.get("source")
                if sid:
                    srv.matrix.unbind(sid, key)
        except Exception as e:
            log("[通道] 清理矩阵绑定失败: %s" % e)
        # 停流 + 关独立服务，再删除通道本体
        try:
            ch.close_service()
        except Exception:
            pass
        try:
            ch.stop()
        except Exception:
            pass
        srv.del_channel(key)
        # 重新定位当前选中项：删空时置 None，界面显示「未选择」
        if srv.channels:
            old = state["index"] if state["index"] is not None else 0
            state["index"] = max(0, min(old, len(srv.channels) - 1))
            fill_cfg(srv.channels[state["index"]].cfg)
        else:
            state["index"] = None
            detail.delete("1.0", "end")
            lbl_ch_title.config(text="当前通道：未选择")
            lbl_ch_state.config(text="○ 空闲", fg=th.FG_MUTED)
        srv.mark_dirty()
        try:
            srv.save_state()
        except Exception:
            pass
        refresh_channels()
        refresh_matrix_data()
        if "topo" in active_pages():
            refresh_topo()
        log("[通道] 已删除 %s（当前共 %d 个通道）" % (key, len(srv.channels)))

    def open_preview():
        """通道预览窗口：取流地址 + 外部播放器 + PIL 内嵌抓帧预览。"""
        ch = current()
        if not ch:
            return messagebox.showinfo("提示", "请先选择一个通道")

        key = ch.control_info()["key"]
        app = ch.cfg.get("app", "live")
        stream = ch.cfg.get("stream", "ch1")
        stop_evt = threading.Event()

        win = tk.Toplevel(root)
        win.title("通道预览 · %s" % key)
        win.configure(bg=th.BG)
        win.geometry("760x620+180+80")
        win.minsize(560, 420)
        win.transient(root)

        def read_urls():
            if not ch.is_running():
                return {}
            src = srv.registry.get(app, stream)
            return src.urls(srv.http_ip()) if src else {}

        buttons = ttk.Frame(win); buttons.pack(fill="x", padx=8, pady=(8, 4))

        def copy_url(u):
            copy_text(u, "取流地址")

        def open_with_player():
            urls = read_urls()
            if not urls:
                return messagebox.showinfo("提示", "通道未运行，请先启动通道再预览", parent=win)
            http_url = urls.get("http-flv") or urls.get("hls") or next(iter(urls.values()))
            player = None
            for name, exe in (("vlc", "vlc"), ("ffplay", "ffplay"), ("potplayer", "potplayer")):
                path = shutil.which(exe)
                if path:
                    player = (name, path)
                    break
            try:
                if player and player[0] == "ffplay":
                    subprocess.Popen([player[1], "-fflags", "nobuffer", "-flags",
                                      "low_delay", "-i", http_url])
                elif player:
                    subprocess.Popen([player[1], http_url])
                else:
                    webbrowser.open(http_url)
                log("[预览] 外部打开 %s → %s" % (http_url, player[0] if player else "浏览器"))
            except Exception as e:
                messagebox.showerror("打开失败", str(e), parent=win)

        ttk.Button(buttons, text="用播放器打开预览", style="Accent.TButton", width=18,
                   command=guard(open_with_player, "打开预览失败")).pack(side="left", padx=3)

        # ---- 取流地址列表（每条一个只读 Entry + 复制按钮）----
        addr_box = tk.LabelFrame(win, text="取流地址（通道未运行时为空，请先启动通道）",
                                 bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT_B, padx=6, pady=6)
        addr_box.pack(fill="x", padx=8, pady=4)
        addr_rows = tk.Frame(addr_box, bg=th.BG_CARD); addr_rows.pack(fill="x")

        def refresh_addrs():
            for w in addr_rows.winfo_children():
                w.destroy()
            urls = read_urls()
            if not urls:
                tk.Label(addr_rows, text="通道未运行或取流失败：请先启动通道再预览。",
                         bg=th.BG_CARD, fg=th.AMBER, font=th.UI_FONT, anchor="w").pack(fill="x", padx=4, pady=6)
                return
            for r, (name, url) in enumerate(urls.items()):
                tk.Label(addr_rows, text=name, bg=th.BG_CARD, fg=th.CYAN,
                         font=th.MONO_SM, width=11, anchor="w").grid(row=r, column=0, sticky="w", pady=2)
                e = tk.Entry(addr_rows, bg="#070b14", fg=th.FG, relief="flat",
                             insertbackground=th.CYAN, font=th.MONO_SM, width=62)
                e.grid(row=r, column=1, sticky="ew", padx=4, pady=2)
                e.insert(0, str(url)); e.config(state="readonly")
                ttk.Button(addr_rows, text="复制", width=7,
                           command=lambda u=str(url): guard(lambda: copy_url(u))()).grid(row=r, column=2, padx=2)
            addr_rows.columnconfigure(1, weight=1)

        ttk.Button(buttons, text="刷新地址", width=10,
                   command=guard(refresh_addrs, "刷新地址失败")).pack(side="left", padx=3)

        # ---- 内嵌预览（ffmpeg 抓帧 → PIL → ImageTk.PhotoImage）----
        frame_box = tk.LabelFrame(win, text="内嵌画面（每 2 秒抓一帧，需 ffmpeg + Pillow）",
                                  bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT_B, padx=6, pady=6)
        frame_box.pack(fill="both", expand=True, padx=8, pady=4)
        lbl_frame = tk.Label(frame_box, text="正在初始化内嵌预览…", bg="#070b14", fg=th.FG_MUTED,
                             font=th.UI_FONT, anchor="center")
        lbl_frame.pack(fill="both", expand=True)

        try:
            from PIL import Image as PILImage, ImageTk
        except Exception:
            PILImage = ImageTk = None
        ff = Z.find_ffmpeg()

        if PILImage is None or ImageTk is None:
            lbl_frame.config(text="Pillow 不可用，仅支持地址列表 + 外部播放器打开")
        elif not ff:
            lbl_frame.config(text="未找到 ffmpeg，仅支持地址列表 + 外部播放器打开")
        else:
            def frame_worker():
                while not stop_evt.is_set():
                    img = None
                    err = ""
                    try:
                        urls = read_urls()
                        url = urls.get("http-flv") or urls.get("hls")
                        if not url:
                            err = "通道未运行或取流失败"
                        else:
                            p = subprocess.run(
                                [ff, "-i", str(url), "-frames:v", "1", "-f", "image2pipe",
                                 "-vcodec", "mjpeg", "pipe:1"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=6)
                            if p.returncode == 0 and p.stdout:
                                img = PILImage.open(io.BytesIO(p.stdout)).convert("RGB")
                            else:
                                err = "通道未运行或取流失败"
                    except Exception as e:
                        err = "抓帧失败：%s" % e
                    if stop_evt.is_set():
                        return

                    def draw(img=img, err=err):
                        try:
                            if not win.winfo_exists():
                                return
                            if img is not None:
                                w = max(320, lbl_frame.winfo_width() or 640)
                                h = max(180, lbl_frame.winfo_height() or 360)
                                img.thumbnail((w, h))
                                photo = ImageTk.PhotoImage(img)
                                lbl_frame.config(image=photo, text="")
                                lbl_frame._photo = photo  # 防止被 GC
                            else:
                                lbl_frame.config(image="", text=err or "通道未运行或取流失败")
                        except Exception:
                            pass
                    try:
                        root.after(0, guard(draw, "预览画面刷新失败"))
                    except Exception:
                        return
                    stop_evt.wait(2.0)

            threading.Thread(target=frame_worker, daemon=True).start()

        def on_close_preview():
            stop_evt.set()
            if stop_evt in preview_stops:
                preview_stops.remove(stop_evt)
            try:
                win.destroy()
            except Exception:
                pass

        win.protocol("WM_DELETE_WINDOW", on_close_preview)
        preview_stops.append(stop_evt)
        refresh_addrs()
        log("[预览] 已打开 %s" % key)

    def rename_current():
        ch = current()
        if not ch:
            return
        new = simpledialog.askstring("重命名流ID", "输入新的流 ID（stream）：",
                                     initialvalue=ch.cfg.get("stream", ""))
        if not new or new == ch.cfg.get("stream"):
            return
        cfg = dict(ch.cfg); key = ch.control_info()["key"]
        cfg["stream"] = new.strip()
        ch.close_service(); ch.stop(); srv.del_channel(key)
        ok, err = srv.add_channel(cfg, auto_start=False)
        if ok:
            state["index"] = len(srv.channels) - 1
            fill_cfg(cfg); refresh_channels(); log("[通道] 已重命名为 " + cfg["app"] + "/" + new)
        else:
            srv.add_channel(dict(ch.cfg), auto_start=False)
            messagebox.showerror("错误", err)

    def ch_start():
        ch = current()
        if not ch:
            return messagebox.showinfo("提示", "请先选择通道")
        ensure_server()
        if not ch.enabled:
            ch.set_enabled(True)
        if not ch.start():
            messagebox.showerror("启动失败", ch.last_error or "请检查输入配置")
        else:
            log("[通道] 已启动 " + ch.control_info()["key"])
        refresh_channels(); update_addr()

    def ch_stop():
        ch = current()
        if ch:
            ch.stop(); log("[通道] 已停止 " + ch.control_info()["key"]); refresh_channels()

    def ch_restart():
        ch = current()
        if ch:
            ok = ch.restart(); log("[通道] 重启 %s → %s" % (ch.control_info()["key"], ok))
            refresh_channels()

    def ch_toggle_enable():
        ch = current()
        if ch:
            ch.set_enabled(not ch.enabled); srv.mark_dirty(); refresh_channels()

    def ch_toggle_auto():
        ch = current()
        if ch:
            ch.set_autostart(not ch.autostart); srv.mark_dirty(); refresh_channels()

    def ch_toggle_service():
        ch = current()
        if not ch:
            return
        if ch.service:
            ch.close_service()
            ch.cfg["service_autostart"] = False
        else:
            p = ch.open_service()
            if p:
                log("[通道] 独立服务 http://%s:%d/index/ （仅本通道）" % (srv.http_ip(), p))
                V["service_port"].set(str(p))
                ch.cfg["service_autostart"] = True
                ch.cfg["service_port"] = p
        srv.mark_dirty(); refresh_channels(); update_addr()

    def ensure_server():
        if not srv.api:
            on_server()

    # ================================================================ 服务器 / 全局（复用 v6）
    def on_server():
        if srv.api:
            srv.stop_http(); btn_server.config(text="▶ 启动服务器")
            lbl_server.config(text="● 服务器未启动", fg=th.FG_MUTED); th.set_lamp(header, th.FG_MUTED)
        else:
            srv.http_port = int(v_http.get() or 8090)
            srv.hook.post_url = V["hook_url"].get().strip()
            if srv.start_http():
                btn_server.config(text="■ 停止服务器")
                lbl_server.config(text="● 服务器运行中 :%d" % srv.http_port, fg=th.GREEN)
                th.set_lamp(header, th.GREEN)
                log("[服务器] REST API + WEB 管理 http://%s:%d/index/" % (srv.http_ip(), srv.http_port))
            else:
                messagebox.showerror("错误", "端口 %d 启动失败（可能被占用）" % srv.http_port)
        store.update({"http_port": int(v_http.get() or 8090), "hook_url": V["hook_url"].get().strip()})
        update_addr()

    def sync_settings():
        store.update({"http_port": int(v_http.get() or 8090),
                      "hook_url": V["hook_url"].get().strip(),
                      "auto_start_server": V["auto_start_server"].get(),
                      "auto_restore_channels": V["auto_restore"].get(),
                      "auto_start_channels": V["auto_start_channels"].get(),
                      "auto_save": V["auto_save"].get()}, autosave=False)
        srv.hook.post_url = V["hook_url"].get().strip()
        for ch in srv.channels:
            ch.set_cfg({"watchdog": V["watchdog"].get()}, apply_now=False)

    def save_now():
        sync_settings()
        ch = current()
        if ch:
            ch.set_cfg(collect_cfg(), apply_now=False)
        srv.save_state(); log("[配置] 已保存到 " + store.path)

    def on_close():
        for _evt in list(preview_stops):
            _evt.set()          # 停止所有预览抓帧线程
        try:
            sync_settings(); srv.save_state()
            # v7.6：记住上次功能页与缩放档位，下次打开直接回到原处，不用重复设置
            store.update({"last_page": state.get("page", "overview"),
                          "ui_zoom": v_zoom.get()})
            srv.stop_all(); srv.stop_http()
            for ch in srv.channels:
                ch.close_service()
        except Exception:
            pass
        root.destroy()

    # ================================================================ 按钮绑定（统一 guard 兜底）
    btn_server.config(command=guard(on_server))
    btn_all_start.config(command=guard(lambda: (ensure_server(), srv.start_all(), refresh_channels())))
    btn_all_stop.config(command=guard(lambda: (srv.stop_all(), refresh_channels())))
    btn_save_now.config(command=guard(save_now))
    btn_web.config(command=guard(lambda: webbrowser.open("http://127.0.0.1:%d/index/" % int(v_http.get() or 8090))))
    btn_ch_add.config(command=guard(lambda: add_channel()))
    btn_ch_del.config(command=guard(del_current))
    btn_ch_start.config(command=guard(ch_start)); btn_ch_stop.config(command=guard(ch_stop))
    btn_ch_restart.config(command=guard(ch_restart)); btn_ch_enable.config(command=guard(ch_toggle_enable))
    btn_ch_auto.config(command=guard(ch_toggle_auto)); btn_ch_service.config(command=guard(ch_toggle_service))
    ch_pick.bind("<<ComboboxSelected>>", on_select)
    tv.bind("<Double-1>", lambda e: guard(lambda: select_channel(tv.index(tv.selection()[0])))() if tv.selection() else None)
    btn_ch_rename.config(command=guard(rename_current))
    btn_ch_refresh.config(command=guard(refresh_channels))
    btn_ch_new.config(command=guard(lambda: add_channel()))
    btn_ch_del_cur.config(command=guard(del_current))
    btn_ch_copy.config(command=guard(copy_current))
    btn_ch_preview.config(command=guard(open_preview, "打开预览失败"))

    btn_scene_new.config(command=guard(on_scene_new)); btn_scene_apply.config(command=guard(on_scene_apply))
    btn_scene_all.config(command=guard(lambda: refresh_scenes(True)))
    btn_scene_save.config(command=guard(on_scene_save, "保存自定义场景失败"))
    btn_scene_del.config(command=guard(on_scene_del, "删除自定义场景失败"))
    btn_probe_devices.config(command=guard(lambda: (show_page("input_center", tab="probe"), run_probe())))
    btn_ndi_scan.config(command=guard(lambda: (show_page("input_center", tab="probe"), run_probe())))
    btn_cam_gen.config(command=guard(lambda: (V["camera_url"].set(build_cam_url()), log("[摄像头] 已生成 URL"))))
    btn_cam_test.config(command=guard(lambda: test_camera()))
    btn_ab_refresh.config(command=guard(update_addr))
    btn_ab_copy.config(command=guard(lambda: copy_text(ab_text.get("1.0", "end"), "地址簿")))
    btn_fmt_copy.config(command=guard(lambda: copy_text(fmt_text.get("1.0", "end"), "格式手册")))
    btn_fmt_export.config(command=guard(lambda: export_manual()))
    btn_probe_run.config(command=guard(run_probe))
    btn_probe_fill.config(command=guard(lambda: fill_from_probe()))
    btn_cfg_export.config(command=guard(lambda: export_cfg()))
    btn_cfg_import.config(command=guard(lambda: import_cfg()))
    btn_cfg_restore.config(command=guard(lambda: (srv.load_state(), select_channel(0) if srv.channels else None, refresh_channels())))
    btn_cfg_open.config(command=guard(lambda: os.startfile(os.path.dirname(store.path))))
    btn_ev_refresh.config(command=guard(refresh_events))
    btn_log_clear.config(command=guard(lambda: txt.delete("1.0", "end")))
    btn_prof_apply.config(command=guard(lambda: apply_profile()))
    btn_prof_save.config(command=guard(lambda: save_profile()))
    btn_prof_del.config(command=guard(lambda: del_profile()))
    btn_apply_restart.config(command=guard(lambda: (current().set_cfg(collect_cfg(), apply_now=True),
                                                    log("[配置] 已应用并重启"), refresh_channels())))

    # ---- v7 新页按钮 ----
    btn_src_add.config(command=guard(lambda: source_dialog(None), "打开新增来源失败"))
    btn_src_edit.config(command=guard(lambda: source_dialog(selected_source_id()) if selected_source_id() else messagebox.showinfo("提示", "请先选择一个来源")))
    btn_src_del.config(command=guard(lambda: del_source(selected_source_id()) if selected_source_id() else messagebox.showinfo("提示", "请先选择一个来源")))
    btn_src_probe.config(command=guard(lambda: probe_sources([selected_source_id()]) if selected_source_id() else messagebox.showinfo("提示", "请先选择一个来源")))
    btn_src_probe_all.config(command=guard(lambda: probe_sources(None)))
    btn_src_refresh.config(command=guard(refresh_source_table))
    btn_mx_refresh.config(command=guard(refresh_matrix_data))
    btn_mx_fail.config(command=guard(matrix_failover))
    btn_mx_setactive.config(command=guard(matrix_set_active))
    btn_tp_refresh.config(command=guard(refresh_topo))
    # 输入采集页 · 来源绑定
    btn_bind_refresh.config(command=guard(lambda: (refresh_bind_sources(), refresh_binding_ui())))
    btn_bind_primary.config(command=guard(lambda: bind_to_channel("primary")))
    btn_bind_backup.config(command=guard(lambda: bind_to_channel("backup")))
    btn_bind_active.config(command=guard(set_active_on_channel))
    btn_bind_failover.config(command=guard(failover_on_channel))
    btn_bind_unbind.config(command=guard(unbind_from_channel))
    btn_bind_direct.config(command=guard(direct_select_source))

    # ================================================================ 页 14：通道设置（一通道一设置，v7.1 新增）
    # 本页控件绑定到与「输入采集 / 输出分发 / 编码画质」完全相同的一批 V 变量，值自动同步；
    # 不改动原页任何控件，fill_cfg 一调用本页随之刷新。
    p = pages["onecfg"]
    oc_guide = tk.Frame(p, bg=th.BG_CARD, highlightbackground=NAV_EDGE, highlightthickness=1)
    oc_guide.pack(fill="x", padx=4, pady=(6, 6))
    tk.Label(oc_guide,
             text="一通道一设置：选中通道 → 输入 → 输出 → 编码 → 保存启动，一屏完成（全功能配置请到 WEB 管理页）",
             bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT_B).pack(anchor="w", padx=12, pady=8)

    oc_canvas = tk.Canvas(p, bg=th.BG, highlightthickness=0)
    oc_sb = ttk.Scrollbar(p, orient="vertical", command=oc_canvas.yview)
    oc_canvas.configure(yscrollcommand=oc_sb.set)
    oc_sb.pack(side="right", fill="y")
    oc_canvas.pack(side="left", fill="both", expand=True)
    oc_inner = tk.Frame(oc_canvas, bg=th.BG)
    oc_canvas.create_window((0, 0), window=oc_inner, anchor="nw")
    oc_inner.bind("<Configure>", lambda e: oc_canvas.configure(scrollregion=oc_canvas.bbox("all")))
    oc_canvas.bind("<MouseWheel>", lambda e: oc_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"))

    # ① 通道：当前通道名 + 常驻通道控制按钮（复用 ch_start/ch_stop/ch_restart）
    g1 = th.card(oc_inner, "① 当前通道与通道控制")
    g1.pack(fill="x", padx=4, pady=4)
    lbl_oc_ch = tk.Label(g1, text="当前通道：未选择", bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT_B)
    lbl_oc_ch.pack(side="left", padx=10, pady=8)
    ttk.Button(g1, text="▶ 启动", style="Accent.TButton", width=9,
               command=guard(ch_start)).pack(side="left", padx=3, pady=8)
    ttk.Button(g1, text="■ 停止", style="Danger.TButton", width=9,
               command=guard(ch_stop)).pack(side="left", padx=3, pady=8)
    ttk.Button(g1, text="↻ 重启", width=9,
               command=guard(ch_restart)).pack(side="left", padx=3, pady=8)
    lbl_oc_state = tk.Label(g1, text="○ 空闲", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT_B)
    lbl_oc_state.pack(side="right", padx=10)

    def refresh_onecfg():
        ch = current()
        if not ch:
            lbl_oc_ch.config(text="当前通道：未选择")
            lbl_oc_state.config(text="○ 空闲", fg=th.FG_MUTED)
            return
        i = ch.control_info()
        lbl_oc_ch.config(text="当前通道：%s" % i["key"])
        lbl_oc_state.config(text="● %s" % i["state"],
                            fg=th.GREEN if i["running"] else (
                                th.RED if i["state"] == "error" else th.FG_MUTED))
    state["refresh_onecfg"] = refresh_onecfg

    # ② 输入：通道直选源（首行）+ 输入大类 + 采集卡 / 屏幕框选（复用 bind 逻辑）
    g2 = th.card(oc_inner, "② 输入：★ 直选来源 → 输入大类 / 采集卡 / 屏幕框选")
    g2.pack(fill="x", padx=4, pady=4)
    # ★ 通道直选源：最常用操作放在第一行，一步把来源池来源设为当前通道源
    tk.Label(g2, text="★ 直选来源", bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT_B).grid(
        row=0, column=0, sticky="w", padx=8, pady=4)
    cb_oc_bind = ttk.Combobox(g2, textvariable=v_bind_src, width=46, state="readonly")
    cb_oc_bind.grid(row=0, column=1, columnspan=2, sticky="w", padx=4, pady=4)
    ttk.Button(g2, text="★ 一键直选为通道源", style="Accent.TButton", width=20,
               command=guard(direct_select_source)).grid(row=0, column=3, sticky="w", padx=4, pady=4)
    # 输入大类（四大类 + 具体方式），与「输入采集」页共享 V["src_group"] / v_method
    tk.Label(g2, text="输入大类", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).grid(
        row=1, column=0, sticky="w", padx=8, pady=4)
    for _ci, (_gk, _glab, _dt, _gd) in enumerate(SRC_GROUPS):
        tk.Radiobutton(g2, text=_glab, variable=V["src_group"], value=_gk,
                       bg=th.BG_CARD, fg=th.FG, selectcolor=th.BG_ELEV,
                       activebackground=th.BG_CARD, font=th.UI_FONT,
                       command=lambda gg=_gk: guard(lambda: on_group_pick(gg))()
                       ).grid(row=1, column=1 + _ci, sticky="w", padx=4, pady=4)
    cb_oc_method = ttk.Combobox(g2, textvariable=v_method, values=[], width=16, state="readonly")
    cb_oc_method.grid(row=2, column=1, columnspan=2, sticky="w", padx=4, pady=4)
    cb_oc_method.bind("<<ComboboxSelected>>", lambda e: guard(on_method_pick)())
    state["method_cbs"].append(cb_oc_method)
    cb_oc_dev = ttk.Combobox(g2, textvariable=V["vdevice"], values=[], width=40, state="normal")
    cb_oc_dev.grid(row=3, column=0, columnspan=3, sticky="w", padx=8, pady=4)
    ttk.Button(g2, text="⌕ 枚举设备", width=12,
               command=guard(lambda: enum_devices_into(cb_oc_dev, V["vdevice"]), "枚举采集卡失败")
               ).grid(row=3, column=3, sticky="w", padx=4, pady=4)
    tk.Entry(g2, textvariable=V["screen_region"], width=22, bg=th.BG_ELEV,
             readonlybackground=th.BG_ELEV, fg=th.FG,
             relief="flat", insertbackground=th.CYAN).grid(row=4, column=0, columnspan=2, sticky="w", padx=8, pady=4)
    ttk.Button(g2, text="▣ 拖拽框选区域", width=16,
               command=guard(start_region_select, "拖拽框选失败")
               ).grid(row=4, column=2, sticky="w", padx=4, pady=4)
    ttk.Button(g2, text="绑为主源", width=10,
               command=guard(lambda: bind_to_channel("primary"))).grid(row=5, column=3, sticky="w", padx=4, pady=4)
    ttk.Button(g2, text="绑为备源", width=10,
               command=guard(lambda: bind_to_channel("backup"))).grid(row=6, column=3, sticky="w", padx=4, pady=4)
    ttk.Button(g2, text="解绑", width=10, style="Danger.TButton",
               command=guard(unbind_from_channel)).grid(row=7, column=3, sticky="w", padx=4, pady=4)
    lbl_oc_bind = tk.Label(g2, text="（未选择通道）", bg=th.BG_CARD, fg=th.FG,
                           font=th.MONO_SM, anchor="w", justify="left", wraplength=980)
    lbl_oc_bind.grid(row=5, column=0, columnspan=3, sticky="w", padx=8, pady=2)
    state["oc_bind_cb"] = cb_oc_bind
    state["oc_bind_label"] = lbl_oc_bind

    # ③ 输出：协议勾选 + 关键地址（复用 OUT_GROUPS 与 V 变量）
    g3 = th.card(oc_inner, "③ 输出：协议勾选与关键地址")
    g3.pack(fill="x", padx=4, pady=4)
    _orow = 0
    for _gname, _items in OUT_GROUPS:
        for _k, _label, _fmt, _params in _items:
            tk.Checkbutton(g3, text=_label, variable=V["out_" + _k], bg=th.BG_CARD, fg=th.FG,
                           selectcolor=th.BG_ELEV, activebackground=th.BG_CARD,
                           font=th.UI_FONT).grid(row=_orow, column=0, sticky="w", padx=8, pady=2)
            _orow += 1
    entry(g3, 0, 1, "组播组", V["group"], 18)
    entry(g3, 0, 3, "组播端口", V["port"], 10)
    entry(g3, 1, 1, "RTMP 推流地址", V["rtmp_url"], 36)
    entry(g3, 2, 1, "SRT 推流地址", V["srt_url"], 36)
    entry(g3, 3, 1, "NDI 源名称", V["ndi_name"], 26)
    entry(g3, 3, 3, "录制文件 .ts", V["record_path"], 28)
    entry(g3, 4, 1, "网卡 IP", V["iface"], 20)
    entry(g3, 4, 3, "单播目标", V["unicast"], 28)

    # ④ 编码：宽高 / 帧率 / 码率 / 编码器（复用 V 变量）
    g4 = th.card(oc_inner, "④ 编码：分辨率 / 帧率 / 码率 / 编码器")
    g4.pack(fill="x", padx=4, pady=4)
    entry(g4, 0, 0, "宽", V["width"], 10); entry(g4, 0, 2, "高", V["height"], 10)
    entry(g4, 0, 4, "帧率 fps", V["fps"], 10)
    entry(g4, 1, 0, "视频码率 kbps", V["vbitrate"], 12)
    combo(g4, 1, 2, "编码器", V["vcodec"], ("libx264", "h264_nvenc", "h264_qsv"), 18)
    entry(g4, 1, 4, "时长秒 (0=持续)", V["seconds"], 12)

    # ⑤ 操作：立即保存 + 启停 + 预览（复用 save_now/ch_start/ch_stop/open_preview）
    g5 = th.card(oc_inner, "⑤ 操作：保存 / 启停 / 预览")
    g5.pack(fill="x", padx=4, pady=4)
    ttk.Button(g5, text="立即保存", style="Accent.TButton", width=12,
               command=guard(save_now)).pack(side="left", padx=6, pady=8)
    ttk.Button(g5, text="▶ 启动", width=10,
               command=guard(ch_start)).pack(side="left", padx=6, pady=8)
    ttk.Button(g5, text="■ 停止", style="Danger.TButton", width=10,
               command=guard(ch_stop)).pack(side="left", padx=6, pady=8)
    ttk.Button(g5, text="▣ 预览", width=10,
               command=guard(open_preview, "打开预览失败")).pack(side="left", padx=6, pady=8)
    tk.Label(g5, text="改动后点「立即保存」；运行中的通道需「重启」后生效。",
             bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).pack(side="left", padx=12, pady=8)

    def del_source(sid):
        s = srv.sources.get(sid)
        if not s:
            return
        if messagebox.askyesno("确认", "删除来源 %s（%s）？\n将同时解除其在转发矩阵中的绑定。" % (sid, s.get("name", ""))):
            srv.del_source(sid)
            log("[来源] 已删除 %s" % sid)
            refresh_source_table()
            if "matrix" in active_pages():
                refresh_matrix_data()
            if "topo" in active_pages():
                refresh_topo()

    def test_camera():
        url = V["camera_url"].get().strip() or build_cam_url()
        if not url or "://" not in url:
            messagebox.showwarning("提示", "请先填摄像头 IP 并生成 URL"); return
        ok, msg = AD.probe_rtsp(url)
        log("[摄像头探测] %s → %s" % (url.split("@")[-1], msg))
        messagebox.showinfo("RTSP 探测", "%s\n\n%s" % (url.replace(V["pwd"].get(), "***"), msg))

    def export_manual():
        f = filedialog.asksaveasfilename(defaultextension=".txt", initialfile="AI-VOX3推拉流格式手册.txt")
        if f:
            open(f, "w", encoding="utf-8").write(FMT.reference_text())
            log("[导出] 格式手册 → " + f)

    def export_cfg():
        f = filedialog.asksaveasfilename(defaultextension=".json", initialfile="AI-VOX3配置.json")
        if f:
            save_now()
            log("[导出] " + ("成功" if store.export(f) else "失败"))

    def import_cfg():
        f = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if f and store.import_from(f):
            srv.load_state(); select_channel(0) if srv.channels else None
            refresh_channels(); refresh_source_table(); log("[导入] 配置已恢复")

    def fill_from_probe():
        r = state["probe"]
        if not r:
            messagebox.showinfo("提示", "请先执行「立即全量探测」"); return
        vids = r["ffmpeg"].get("video_devices", [])
        auds = r["ffmpeg"].get("audio_devices", [])
        ch = current()
        if not ch:
            return
        patch = {"iface": r["network"]["recommended_iface"]}
        if vids:
            patch["vdevice"] = vids[0]
        if auds:
            patch["mic"] = auds[0]
        ch.set_cfg(patch, apply_now=False); srv.mark_dirty()
        fill_cfg(ch.cfg); log("[探测] 已回填网卡与首个采集设备")

    def apply_profile():
        n = V["profile_name"].get().strip()
        ch = current()
        if not n or not ch:
            return
        cfg = dict(ch.cfg)
        srv.profile_lib.apply_to(n, cfg)
        ch.set_cfg(cfg, apply_now=False); srv.mark_dirty()
        fill_cfg(ch.cfg); log("[预设] 已套用 " + n)

    def save_profile():
        n = V["profile_name"].get().strip()
        if not n:
            n = simpledialog.askstring("保存预设", "预设名称：")
        if not n:
            return
        c = collect_cfg()
        srv.profile_lib.put(n, {"rtmp_url": c["rtmp_url"], "srt_url": c["srt_url"],
                                "group": c["group"], "unicast": c["unicast"],
                                "ndi_name": c["ndi_name"], "note": "保存于 " + time.strftime("%Y-%m-%d %H:%M")})
        cb_prof.config(values=srv.profile_lib.names()); V["profile_name"].set(n)
        log("[预设] 已保存 " + n)

    def del_profile():
        n = V["profile_name"].get().strip()
        if n and srv.profile_lib.remove(n):
            cb_prof.config(values=srv.profile_lib.names()); log("[预设] 已删除 " + n)

    # ================================================================ 定时刷新
    def tick():
        try:
            if ({"channels", "overview", "onecfg"} & active_pages()):
                refresh_channels()
                if "onecfg" in active_pages() and state.get("refresh_onecfg"):
                    state["refresh_onecfg"]()
                try:
                    dash.refresh(srv.dashboard())
                except Exception:
                    pass
                guard(refresh_stat_cards, "统计卡片刷新失败")()
            if srv.api:
                lbl_server.config(text="● 服务器运行中 :%d" % srv.http_port, fg=th.GREEN)
        except Exception:
            pass
        root.after(1500, tick)

    # ================================================================ 启动恢复
    if store.get("auto_restore", True) and store.get("channels"):
        try:
            srv.load_state()
            log("[配置] 已自动恢复 %d 个通道 / %d 个来源" %
                (len(srv.channels), len(srv.sources.to_list())))
        except Exception as e:
            log("[配置] 恢复失败: " + str(e))
    if not srv.channels:
        add_channel()
    else:
        state["index"] = 0
        fill_cfg(srv.channels[0].cfg)
        refresh_channels()
    refresh_scenes()
    sync_source_ui()
    refresh_bind_sources()
    refresh_binding_ui()
    if store.get("auto_start_server", True):
        on_server()
    if store.get("auto_start_channels", False):
        srv.start_all()
    # v7.6：恢复缩放档位与上次所在功能页（一次设置，长期生效）
    try:
        _z = store.get("ui_zoom", "自动")
        if _z in ZOOMS:
            v_zoom.set(_z); v_zoom2.set(_z)
            scaler.set_mode(_z)
    except Exception:
        pass
    scaler.snapshot()          # 全部页面构建完毕后再纳入自动缩放
    _last = store.get("last_page", "overview")
    show_page(_last if (_last in PAGES or _last in MERGES) else "overview")
    log("AI-VOX3 MediaServer v%s 就绪：%d 项功能一次点击直达 · 通道一次选择全模块生效 · 顶部/底部总览与自动缩放" %
        (VERSION, len(DIRECT_PAGES)))
    log("WEB 端 http://127.0.0.1:%s/index/ 同权限管理" % v_http.get())
    log("局域网发现 %s:%d 已随服务器启动，接收端可自动填入地址" %
        (LD.DISCOVERY_GROUP, LD.DISCOVERY_PORT))
    tick()
    root.mainloop()


if __name__ == "__main__":
    run_gui()
