#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
console_v6.py —— AI-VOX3 MediaServer v6 管理控制台（分类导航式工作台）

针对 v5 的可用性问题重做：
  · 功能按类分区：总览 / 通道控制 / 场景向导 / 输入采集 / 输出分发 / 编码画质
                   / 地址与格式 / 自动探测 / 系统设置 / 日志事件
  · 组合分类：12 个场景模板按 6 大用途分组，一键成套套用输入×输出×编码
  · 通道独立控制：启动/停止/重启/启用禁用/自动启动/独立服务端口/独立状态与错误
  · 自动探测：ffmpeg、采集卡/摄像头/麦克风、NDI 源、网卡、端口、协议可用性，结果直接回填下拉框
  · 协议保存设置：配置防抖自动落盘、启动自动恢复、协议预设库保存/套用/导入导出
  · 推送取流格式：地址簿 + 完整格式手册 + VLC/ffplay/OBS/ffmpeg 现成命令 + 一键复制
"""
import os
import sys
import json
import time
import threading
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

import ui_theme as th
from av_server import auto_iface_ip
import camera_presets
import formats as FMT
import profiles as PF
import autodetect as AD
import zlm_server as Z
import dashboard_view as DV

VERSION = "6.0.0"
PAGES = [
    ("overview", "▣  总览大屏"), ("channels", "▤  通道控制"),
    ("wizard", "✦  场景向导"), ("input", "◉  输入采集"),
    ("output", "◎  输出分发"), ("encode", "⚙  编码画质"),
    ("address", "⌁  地址与格式"), ("probe", "⌕  自动探测"),
    ("settings", "⚒  系统设置"), ("logs", "▷  日志事件"),
]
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
]


def run_gui():
    root = tk.Tk()
    header, content = th.setup(root, "AI-VOX3 MediaServer  v6",
                               "单一服务器 · 多通道独立控制 · 按功能分类 · 推拉流格式完整手册",
                               size="1460x940", minsize=(1260, 760))
    root.protocol("WM_DELETE_WINDOW", lambda: on_close())

    srv = Z.MediaServer(http_port=8090, on_log=lambda s: log(s),
                        on_event=lambda n, d: on_hook(n, d))
    store = srv.store
    state = {"index": None, "loading": False, "probe": None, "page": "overview",
             "save_timer": None, "nav": {}}

    # ================================================================ 顶部服务器条
    top = tk.Frame(content, bg=th.BG_CARD)
    top.pack(fill="x", pady=(0, 8))
    tk.Label(top, text="HTTP 端口", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).pack(side="left", padx=(10, 4))
    v_http = tk.StringVar(value=str(store.get("http_port", 8090)))
    tk.Entry(top, textvariable=v_http, width=7, bg=th.BG_ELEV, fg=th.FG, relief="flat",
             insertbackground=th.CYAN).pack(side="left", padx=2)
    btn_server = ttk.Button(top, text="▶ 启动服务器", style="Accent.TButton", width=14)
    btn_server.pack(side="left", padx=8)
    ttk.Separator(top, orient="vertical").pack(side="left", fill="y", padx=8)
    btn_all_start = ttk.Button(top, text="全部启动", width=10); btn_all_start.pack(side="left", padx=2)
    btn_all_stop = ttk.Button(top, text="全部停止", width=10); btn_all_stop.pack(side="left", padx=2)
    btn_save_now = ttk.Button(top, text="立即保存", width=10); btn_save_now.pack(side="left", padx=2)
    btn_web = ttk.Button(top, text="打开WEB管理", width=12); btn_web.pack(side="left", padx=2)
    lbl_server = tk.Label(top, text="● 服务器未启动", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT_B)
    lbl_server.pack(side="right", padx=12)

    # ================================================================ 主体：左导航 + 右工作区
    body = tk.Frame(content, bg=th.BG)
    body.pack(fill="both", expand=True)

    left = tk.Frame(body, bg=th.BG_CARD, width=228)
    left.pack(side="left", fill="y", padx=(0, 8))
    left.pack_propagate(False)
    tk.Label(left, text="功能分区", bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT_B).pack(anchor="w", padx=12, pady=(12, 6))
    for key, label in PAGES:
        b = tk.Button(left, text=label, anchor="w", bg=th.BG_CARD, fg=th.FG_MUTED,
                      font=th.UI_FONT, bd=0, relief="flat", padx=14, pady=7,
                      activebackground=th.BG_ELEV, activeforeground=th.CYAN,
                      command=lambda k=key: show_page(k))
        b.pack(fill="x", padx=6, pady=1)
        state["nav"][key] = b
    ttk.Separator(left).pack(fill="x", padx=10, pady=10)
    tk.Label(left, text="通道列表（点击切换）", bg=th.BG_CARD, fg=th.CYAN,
             font=th.UI_FONT_B).pack(anchor="w", padx=12, pady=(0, 6))
    lf = tk.Frame(left, bg=th.BG_CARD); lf.pack(fill="both", expand=True, padx=8)
    sb = tk.Scrollbar(lf); sb.pack(side="right", fill="y")
    ch_list = tk.Listbox(lf, bg="#070b14", fg=th.FG, font=th.MONO, bd=0,
                         selectbackground="#0e7490", selectforeground="#ffffff",
                         yscrollcommand=sb.set, height=12)
    ch_list.pack(fill="both", expand=True); sb.config(command=ch_list.yview)
    lrow = tk.Frame(left, bg=th.BG_CARD); lrow.pack(fill="x", padx=8, pady=8)
    btn_ch_add = ttk.Button(lrow, text="＋", width=4); btn_ch_add.pack(side="left", padx=2)
    btn_ch_del = ttk.Button(lrow, text="－", width=4); btn_ch_del.pack(side="left", padx=2)
    tk.Label(lrow, text="配置自动保存", bg=th.BG_CARD, fg=th.GREEN, font=th.MONO_SM).pack(side="right", padx=4)

    right = tk.Frame(body, bg=th.BG)
    right.pack(side="left", fill="both", expand=True)

    # ---- 通道独立控制条（常驻）----
    ctrl = tk.Frame(right, bg=th.BG_CARD)
    ctrl.pack(fill="x", pady=(0, 8))
    lbl_ch_title = tk.Label(ctrl, text="当前通道：未选择", bg=th.BG_CARD, fg=th.CYAN,
                            font=th.UI_FONT_B)
    lbl_ch_title.pack(side="left", padx=(10, 12))
    btn_ch_start = ttk.Button(ctrl, text="▶ 启动", style="Accent.TButton", width=9)
    btn_ch_stop = ttk.Button(ctrl, text="■ 停止", style="Danger.TButton", width=9)
    btn_ch_restart = ttk.Button(ctrl, text="↻ 重启", width=9)
    btn_ch_enable = ttk.Button(ctrl, text="启用: 开", width=10)
    btn_ch_auto = ttk.Button(ctrl, text="自启: 关", width=10)
    btn_ch_service = ttk.Button(ctrl, text="独立服务: 关", width=13)
    for b in (btn_ch_start, btn_ch_stop, btn_ch_restart, btn_ch_enable, btn_ch_auto, btn_ch_service):
        b.pack(side="left", padx=2, pady=7)
    lbl_ch_state = tk.Label(ctrl, text="○ 空闲", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT_B)
    lbl_ch_state.pack(side="right", padx=12)

    pages_holder = tk.Frame(right, bg=th.BG)
    pages_holder.pack(fill="both", expand=True)
    pages = {}
    for key, _ in PAGES:
        f = tk.Frame(pages_holder, bg=th.BG)
        pages[key] = f

    # ---- 底部日志（常驻）----
    log_card = th.card(content, "实时日志 / 事件（所有页面可见）")
    log_card.pack(fill="x", pady=(8, 0))
    txt = th.stat_text(log_card, height=6)
    txt.pack(fill="both", expand=True, padx=4, pady=4)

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

    def on_hook(name, data):
        if name in ("on_play", "on_publish", "on_stream_changed", "on_server_start"):
            log("[Hook] %s %s" % (name, str(data)[:90]))

    def entry(parent, row, col, label, var, width=22, readonly=False):
        tk.Label(parent, text=label, bg=th.BG_CARD, fg=th.FG_MUTED,
                 font=th.UI_FONT).grid(row=row, column=col, sticky="w", padx=6, pady=4)
        e = tk.Entry(parent, textvariable=var, width=width, bg=th.BG_ELEV, fg=th.FG,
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
    sv("url", ""); sv("camera_url", ""); sv("brand", "hikvision"); sv("ip", "")
    sv("user", "admin"); sv("pwd", ""); sv("rtsp_port", "554"); sv("chn", "1")
    sv("stream_type", "main"); bv("use_ipc", False)
    sv("vdevice", ""); sv("mic", ""); sv("ndi_device", ""); sv("ndi_audio", "")
    sv("screen_mode", "desktop"); sv("screen_region", "0,0,1280,720")
    sv("window_title", ""); sv("screen_audio", "none")
    for k, _lbl, _f, _p in [x for g in OUT_GROUPS for x in g[1]]:
        bv("out_" + k, k in ("multicast", "flv"))
    sv("group", "239.255.43.101"); sv("port", "6001")
    sv("unicast", "127.0.0.1:6101"); sv("iface", auto_iface_ip() or "127.0.0.1"); sv("ttl", "1")
    sv("rtmp_url", ""); sv("srt_url", ""); sv("ndi_name", "AI-VOX3-CH1"); sv("record_path", "")
    sv("width", "1280"); sv("height", "720"); sv("fps", "25")
    sv("vbitrate", "2000"); sv("vcodec", "libx264"); sv("seconds", "0")
    sv("service_port", "0"); sv("profile_name", "")
    # 系统设置
    sv("hook_url", store.get("hook_url", "")); bv("auto_start_server", store.get("auto_start_server", True))
    bv("auto_restore", store.get("auto_restore_channels", True))
    bv("auto_start_channels", store.get("auto_start_channels", False))
    bv("auto_save", store.get("auto_save", True)); bv("watchdog", True)

    def _int(v, d=0):
        try:
            return int(str(v.get()).strip() or d)
        except Exception:
            return d

    def collect_cfg():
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
        sync_source_ui()
        update_addr()

    # ---- 配置改动：自动同步到通道 + 防抖自动落盘 ----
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
    dash = DV.DashboardView(p, srv)
    dash.widget().pack(fill="both", expand=True)

    # ================================================================ 页 2：通道控制
    p = pages["channels"]
    bar = tk.Frame(p, bg=th.BG_CARD); bar.pack(fill="x", pady=(0, 6))
    tk.Label(bar, text="每通道独立：启停 / 重启 / 启用 / 自动启动 / 独立服务端口 / 状态与错误",
             bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).pack(side="left", padx=10, pady=8)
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
        # 左侧列表
        ch_list.delete(0, "end")
        for c in srv.channels:
            i = c.control_info()
            mark = "●" if i["running"] else ("!" if i["state"] == "error" else "○")
            ch_list.insert("end", " %s %s" % (mark, i["key"]))
        if state["index"] is not None and state["index"] < ch_list.size():
            ch_list.selection_clear(0, "end"); ch_list.selection_set(state["index"])
        # 控制按钮状态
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

    # ================================================================ 页 3：场景向导
    p = pages["wizard"]
    wtop = th.card(p, "① 按用途选择组合分类（输入源 × 输出协议 × 编码参数成套）")
    wtop.pack(fill="x", padx=4, pady=4)
    v_cat = tk.StringVar(value=PF.CATEGORIES[0])
    cat_frame = tk.Frame(wtop, bg=th.BG_CARD); cat_frame.pack(fill="x", pady=4)
    for c in PF.CATEGORIES:
        tk.Radiobutton(cat_frame, text=c, variable=v_cat, value=c, bg=th.BG_CARD, fg=th.FG,
                       selectcolor=th.BG_ELEV, activebackground=th.BG_CARD, font=th.UI_FONT,
                       command=lambda: refresh_scenes()).pack(side="left", padx=8)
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
    for b in (btn_scene_new, btn_scene_apply, btn_scene_all):
        b.pack(side="left", padx=6, pady=8)
    lbl_wizard = tk.Label(wbtn, text="提示：新建后到「输入采集」补齐必填项即可启动",
                          bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT)
    lbl_wizard.pack(side="left", padx=12)

    scene_ids = []
    def refresh_scenes(all_cat=False):
        scene_ids.clear(); sc_tv.delete(*sc_tv.get_children())
        for s in PF.SCENES:
            if not all_cat and s["category"] != v_cat.get():
                continue
            need = ", ".join({"ip": "摄像头IP", "user": "用户名", "pwd": "密码",
                              "rtmp_url": "RTMP地址", "srt_url": "SRT地址", "url": "拉流URL",
                              "vdevice": "采集设备", "ndi_device": "NDI源"}.get(x, x)
                             for x in s["required"]) or "无（可直接启动）"
            sc_tv.insert("", "end", values=(s["name"], s["desc"], need))
            scene_ids.append(s["id"])

    def chosen_scene():
        sel = sc_tv.selection()
        if not sel:
            return None
        idx = sc_tv.index(sel[0])
        return PF.get_scene(scene_ids[idx]) if 0 <= idx < len(scene_ids) else None

    def apply_scene_to(cfg, sid, index):
        c = PF.apply_scene(sid, cfg, index)
        return c

    def on_scene_new():
        s = chosen_scene()
        if not s:
            messagebox.showinfo("提示", "请先选择一个组合模板"); return
        idx = len(srv.channels) + 1
        base = srv.default_channel(idx)
        cfg = apply_scene_to(base, s["id"], idx)
        cfg["name"] = s["name"]
        ok, err = srv.add_channel(cfg, auto_start=False)
        if not ok:
            messagebox.showerror("错误", err); return
        state["index"] = len(srv.channels) - 1
        fill_cfg(cfg); refresh_channels()
        missing = PF.scene_missing_fields(s["id"], cfg)
        log("[向导] 已按「%s」新建 %s" % (s["name"], cfg["app"] + "/" + cfg["stream"]))
        if missing:
            messagebox.showinfo("还差一步", "请到「输入采集」补齐：\n  " + "、".join(missing) + "\n\n" + s["tips"])
            show_page("input")
        else:
            messagebox.showinfo("完成", "配置已就绪：%s\n\n%s\n\n点「▶ 启动」即可发流。" % (s["name"], s["tips"]))

    def on_scene_apply():
        ch = current(); s = chosen_scene()
        if not ch or not s:
            messagebox.showinfo("提示", "请先选择通道和组合模板"); return
        cfg = apply_scene_to(ch.cfg, s["id"], int(ch.cfg.get("index", 1) or 1))
        cfg["name"] = s["name"]
        ch.set_cfg(cfg, apply_now=False); srv.mark_dirty()
        fill_cfg(ch.cfg); refresh_channels()
        missing = PF.scene_missing_fields(s["id"], ch.cfg)
        log("[向导] 当前通道已套用「%s」" % s["name"])
        if missing:
            messagebox.showinfo("还差一步", "请补齐：\n  " + "、".join(missing) + "\n\n" + s["tips"])
            show_page("input")
    v_cat.trace_add("write", lambda *_: refresh_scenes())

    # ================================================================ 页 4：输入采集
    p = pages["input"]
    src_card = th.card(p, "① 输入源分类（六类，按类型只显示相关参数）")
    src_card.pack(fill="x", padx=4, pady=4)
    for i, (k, lab, desc) in enumerate(SRC_LABELS):
        tk.Radiobutton(src_card, text=lab, variable=V["source"], value=k, bg=th.BG_CARD, fg=th.FG,
                       selectcolor=th.BG_ELEV, activebackground=th.BG_CARD, font=th.UI_FONT,
                       command=lambda: sync_source_ui()).grid(row=0, column=i, sticky="w", padx=8, pady=4)
    lbl_src_desc = tk.Label(src_card, text="", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT)
    lbl_src_desc.grid(row=1, column=0, columnspan=6, sticky="w", padx=10, pady=(0, 6))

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
        show = set(SRC_ROWS.get(s, []))
        for key, (lab, wdg, r) in rows.items():
            if key in show:
                col = 0 if key not in ("user", "pwd", "rtsp_port", "stream_type", "screen_region", "screen_audio") else 2
                lab.grid(row=r, column=col, sticky="w", padx=6, pady=3)
                wdg.grid(row=r, column=col + 1, sticky="w", padx=4, pady=3)
            else:
                lab.grid_forget(); wdg.grid_forget()
        for k, _l, desc in SRC_LABELS:
            if k == s:
                lbl_src_desc.config(text="　" + desc)
                break
        update_camurl()
    V["source"].trace_add("write", sync_source_ui)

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
        V[k].trace_add("write", update_camurl)

    # ================================================================ 页 5：输出分发
    p = pages["output"]
    hint = th.card(p, "输出按协议族分组：勾选即启用；一次编码，所有协议共享同一路流")
    hint.pack(fill="x", padx=4, pady=4)
    tk.Label(hint, text="组播/单播=IPTV低延迟  ·  HTTP-FLV/HLS=播放器网页  ·  RTMP/SRT=转推外部平台  ·  NDI=导播生态  ·  录制=留档",
             bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).pack(anchor="w", padx=8, pady=4)
    out_scroll = tk.Frame(p, bg=th.BG); out_scroll.pack(fill="both", expand=True)
    for gi, (gname, items) in enumerate(OUT_GROUPS):
        g = th.card(out_scroll, gname); g.pack(fill="x", padx=4, pady=4)
        for i, (k, label, fmt, params) in enumerate(items):
            tk.Checkbutton(g, text=label, variable=V["out_" + k], bg=th.BG_CARD, fg=th.FG,
                           selectcolor=th.BG_ELEV, activebackground=th.BG_CARD,
                           font=th.UI_FONT_B).grid(row=i * 2, column=0, sticky="w", padx=8, pady=(6, 0))
            tk.Label(g, text="格式: %s    参数: %s" % (fmt, params), bg=th.BG_CARD,
                     fg=th.FG_MUTED, font=th.MONO_SM).grid(row=i * 2, column=1, columnspan=4,
                                                           sticky="w", padx=6)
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

    # ================================================================ 页 6：编码画质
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
                   command=lambda w=w, h=h, f=f, b=b: (
                       V["width"].set(w), V["height"].set(h), V["fps"].set(f), V["vbitrate"].set(b),
                       log("[画质] 已套用 %dx%d@%d %dkbps" % (w, h, f, b)))
                   ).grid(row=i // 3, column=i % 3, padx=6, pady=6)
    tk.Checkbutton(p, text="启用通道看门狗（编码意外退出自动重连 3 次）", variable=V["watchdog"],
                   bg=th.BG, fg=th.FG, selectcolor=th.BG_ELEV, font=th.UI_FONT).pack(anchor="w", padx=10, pady=8)
    btn_apply_restart = ttk.Button(p, text="应用当前配置并重启本通道", style="Accent.TButton", width=24)
    btn_apply_restart.pack(anchor="w", padx=10)

    # ================================================================ 页 7：地址与格式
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
            txt = "\n".join(L)
            ab_text.delete("1.0", "end"); ab_text.insert("1.0", txt)
        except Exception as e:
            log("[地址簿] 生成失败: " + str(e))

    # ================================================================ 页 8：自动探测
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
        # 回填下拉框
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
                root.after(0, lambda: apply_probe(r))
            except Exception as e:
                root.after(0, lambda: log("[探测] 失败: " + str(e)))
        threading.Thread(target=worker, daemon=True).start()

    # ================================================================ 页 9：系统设置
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
    lbl_cfg_path = tk.Label(sbtn, text="", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.MONO_SM)
    lbl_cfg_path.pack(side="left", padx=12)
    lbl_cfg_path.config(text=store.path)
    info = th.card(p, "说明")
    info.pack(fill="both", expand=True, padx=4, pady=4)
    tk.Label(info, text=(
        "· 配置保存在 %APPDATA%\\AI-VOX3\\mediaserver_v6.json，协议预设保存在 protocol_profiles_v6.json\n"
        "· WEB 管理页与软件端使用同一套 REST API、同一份配置，权限完全对等\n"
        "· 通道独立服务可为单通道开独立 HTTP 端口，独立端口只能访问该通道的流与 API\n"
        "· 输入/输出/编码任何改动都会自动落盘；正在运行的通道需「重启」后生效\n"
        "· ffmpeg 未内置：运行交付目录里的「安装ffmpeg到本目录.bat」复制到程序目录\n"
        "· NDI 功能依赖 NDI 6 Tools Runtime；RTMP/SRT 推流需要外部服务端"),
        bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT, justify="left").pack(anchor="w", padx=10, pady=10)

    # ================================================================ 页 10：日志事件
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

    # ================================================================ 页面切换
    def show_page(key):
        for k, f in pages.items():
            f.pack_forget()
        pages[key].pack(fill="both", expand=True)
        for k, b in state["nav"].items():
            b.config(bg="#0e7490" if k == key else th.BG_CARD,
                     fg="#ffffff" if k == key else th.FG_MUTED)
        state["page"] = key
        if key == "channels":
            refresh_channels()
        elif key == "address":
            update_addr()
        elif key == "logs":
            refresh_events()

    # ================================================================ 通道操作
    def select_channel(i):
        if i is None or i >= len(srv.channels):
            return
        state["index"] = i
        fill_cfg(srv.channels[i].cfg)
        refresh_channels()

    def on_select(_=None):
        sel = ch_list.curselection()
        if sel:
            select_channel(sel[0])

    def add_channel(cfg=None):
        idx = len(srv.channels) + 1
        c = cfg or srv.default_channel(idx)
        if not cfg:
            c = PF.apply_scene(store.get("last_scene", "verify"), c, idx)
        ok, err = srv.add_channel(c, auto_start=False)
        if ok:
            state["index"] = len(srv.channels) - 1
            fill_cfg(c); refresh_channels()
            log("[通道] 已添加 " + c["app"] + "/" + c["stream"])
        else:
            messagebox.showerror("错误", err)

    def del_current():
        ch = current()
        if not ch:
            return
        key = ch.control_info()["key"]
        if messagebox.askyesno("确认", "删除通道 %s ？" % key):
            ch.close_service(); srv.del_channel(key)
            state["index"] = None if not srv.channels else 0
            if srv.channels:
                fill_cfg(srv.channels[0].cfg)
            refresh_channels()

    def rename_current():
        ch = current()
        if not ch:
            return
        import tkinter.simpledialog as sd
        new = sd.askstring("重命名流ID", "输入新的流 ID（stream）：", initialvalue=ch.cfg.get("stream", ""))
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

    # ================================================================ 服务器 / 全局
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
        try:
            sync_settings(); srv.save_state()
            srv.stop_all(); srv.stop_http()
            for ch in srv.channels:
                ch.close_service()
        except Exception:
            pass
        root.destroy()

    # ================================================================ 按钮绑定
    btn_server.config(command=on_server)
    btn_all_start.config(command=lambda: (ensure_server(), srv.start_all(), refresh_channels()))
    btn_all_stop.config(command=lambda: (srv.stop_all(), refresh_channels()))
    btn_save_now.config(command=save_now)
    btn_web.config(command=lambda: __import__("webbrowser").open("http://127.0.0.1:%d/index/" % int(v_http.get() or 8090)))
    btn_ch_add.config(command=lambda: add_channel())
    btn_ch_del.config(command=del_current)
    btn_ch_start.config(command=ch_start); btn_ch_stop.config(command=ch_stop)
    btn_ch_restart.config(command=ch_restart); btn_ch_enable.config(command=ch_toggle_enable)
    btn_ch_auto.config(command=ch_toggle_auto); btn_ch_service.config(command=ch_toggle_service)
    ch_list.bind("<<ListboxSelect>>", on_select)
    tv.bind("<Double-1>", lambda e: (select_channel(tv.index(tv.selection()[0])) if tv.selection() else None))
    btn_ch_rename.config(command=rename_current)
    btn_ch_refresh.config(command=refresh_channels)
    btn_scene_new.config(command=on_scene_new); btn_scene_apply.config(command=on_scene_apply)
    btn_scene_all.config(command=lambda: (v_cat.set("全部"), refresh_scenes(True)))
    btn_probe_devices.config(command=lambda: (show_page("probe"), run_probe()))
    btn_ndi_scan.config(command=lambda: (show_page("probe"), run_probe()))
    btn_cam_gen.config(command=lambda: (V["camera_url"].set(build_cam_url()), log("[摄像头] 已生成 URL")))
    btn_cam_test.config(command=lambda: test_camera())
    btn_ab_refresh.config(command=update_addr)
    btn_ab_copy.config(command=lambda: copy_text(ab_text.get("1.0", "end"), "地址簿"))
    btn_fmt_copy.config(command=lambda: copy_text(fmt_text.get("1.0", "end"), "格式手册"))
    btn_fmt_export.config(command=lambda: export_manual())
    btn_probe_run.config(command=run_probe)
    btn_probe_fill.config(command=lambda: fill_from_probe())
    btn_cfg_export.config(command=lambda: export_cfg())
    btn_cfg_import.config(command=lambda: import_cfg())
    btn_cfg_restore.config(command=lambda: (srv.load_state(), select_channel(0) if srv.channels else None, refresh_channels()))
    btn_cfg_open.config(command=lambda: __import__("os").startfile(os.path.dirname(store.path)))
    btn_ev_refresh.config(command=refresh_events)
    btn_log_clear.config(command=lambda: txt.delete("1.0", "end"))
    btn_prof_apply.config(command=lambda: apply_profile())
    btn_prof_save.config(command=lambda: save_profile())
    btn_prof_del.config(command=lambda: del_profile())
    btn_apply_restart.config(command=lambda: (current().set_cfg(collect_cfg(), apply_now=True),
                                              log("[配置] 已应用并重启"), refresh_channels()))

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
            refresh_channels(); log("[导入] 配置已恢复")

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
            import tkinter.simpledialog as sd
            n = sd.askstring("保存预设", "预设名称：")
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
        if state["page"] in ("channels", "overview"):
            refresh_channels()
            try:
                dash.refresh(srv.dashboard())
            except Exception:
                pass
        if srv.api:
            lbl_server.config(text="● 服务器运行中 :%d" % srv.http_port, fg=th.GREEN)
        root.after(1500, tick)

    # ================================================================ 启动恢复
    if store.get("auto_restore", True) and store.get("channels"):
        try:
            srv.load_state()
            log("[配置] 已自动恢复 %d 个通道" % len(srv.channels))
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
    if store.get("auto_start_server", True):
        on_server()
    if store.get("auto_start_channels", False):
        srv.start_all()
    show_page("overview")
    log("AI-VOX3 MediaServer v%s 就绪：左栏按功能分类，通道独立控制，配置自动保存" % VERSION)
    log("推拉流完整格式见「地址与格式」页；WEB 端 http://127.0.0.1:%s/index/ 同权限管理" % v_http.get())
    tick()
    root.mainloop()


if __name__ == "__main__":
    run_gui()
