#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
zlm_gui.py —— AI-VOX3 MediaServer v5 管理控制台

单一服务器 + 多通道组播单播的图形管理界面（参照 ZLMediaKit 管理后台 / SRS 控制台）。
布局：顶部服务器控制 → 左侧流注册表列表 → 右侧单流配置（输入/输出/编码）→ 底部拉流地址 + 日志。
"""
import os
import sys
import json
import time
import threading
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

import ui_theme as th
from av_server import find_ffmpeg, auto_iface_ip
import camera_presets
import zlm_server as Z
import dashboard_view as DV

CONFIG_FILE = os.path.join(os.environ.get("APPDATA", "."), "aivox3_zlm_v5.json")


def run_gui():
    root = tk.Tk()
    header, content = th.setup(root, "AI-VOX3 MediaServer  v5",
                               "单一服务器 · 多通道组播单播 · 参照 ZLMediaKit / SRS 架构",
                               size="1380x880", minsize=(1180, 720))
    root.protocol("WM_DELETE_WINDOW", lambda: on_close())

    # ---------------------------------------------------------------- 状态
    srv = Z.MediaServer(http_port=8090, on_log=lambda s: log(s), on_event=lambda n, d: on_hook(n, d))
    selected = {"index": None}
    widgets = {}

    def log(msg):
        try:
            ts = time.strftime("%H:%M:%S")
            txt.insert("end", "[%s] %s\n" % (ts, msg))
            txt.see("end")
        except Exception:
            pass

    def on_hook(name, data):
        if name == "on_play":
            log("[Hook] %s 观众接入 %s/%s" % (data.get("schema"), data.get("app"), data.get("stream")))

    # ---------------------------------------------------------------- 顶部服务器控制条
    top = tk.Frame(content, bg=th.BG_CARD)
    top.pack(fill="x", pady=(0, 8))
    tk.Label(top, text="HTTP 端口", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).pack(side="left", padx=(10, 4))
    v_port = tk.StringVar(value="8090")
    tk.Entry(top, textvariable=v_port, width=7, bg=th.BG_ELEV, fg=th.FG,
             insertbackground=th.CYAN, relief="flat").pack(side="left", padx=2)
    btn_http = ttk.Button(top, text="▶ 启动服务器", style="Accent.TButton", width=14)
    btn_http.pack(side="left", padx=8)
    tk.Label(top, text="WebHook POST", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).pack(side="left", padx=(16, 4))
    v_hook = tk.StringVar(value="")
    tk.Entry(top, textvariable=v_hook, width=24, bg=th.BG_ELEV, fg=th.FG,
             insertbackground=th.CYAN, relief="flat").pack(side="left", padx=2)
    ttk.Separator(top, orient="vertical").pack(side="left", fill="y", padx=10)
    btn_save = ttk.Button(top, text="保存配置", width=10)
    btn_save.pack(side="left", padx=3)
    btn_load = ttk.Button(top, text="加载配置", width=10)
    btn_load.pack(side="left", padx=3)
    lbl_srv = tk.Label(top, text="● 服务器未启动", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT_B)
    lbl_srv.pack(side="right", padx=10)

    # ---------------------------------------------------------------- 主体：左列表 + 右配置
    body = tk.Frame(content, bg=th.BG)
    body.pack(fill="both", expand=True)

    left = tk.Frame(body, bg=th.BG_CARD, width=290)
    left.pack(side="left", fill="y", padx=(0, 8))
    left.pack_propagate(False)
    tk.Label(left, text="流注册表 (app/stream)", bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT_B).pack(anchor="w", padx=10, pady=(10, 4))
    list_frame = tk.Frame(left, bg=th.BG_CARD)
    list_frame.pack(fill="both", expand=True, padx=8, pady=4)
    scroll = tk.Scrollbar(list_frame)
    scroll.pack(side="right", fill="y")
    listbox = tk.Listbox(list_frame, bg="#070b14", fg=th.FG, selectbackground="#0e7490",
                         selectforeground="#ffffff", font=th.MONO, bd=0,
                         yscrollcommand=scroll.set, height=18)
    listbox.pack(fill="both", expand=True)
    scroll.config(command=listbox.yview)
    btn_row = tk.Frame(left, bg=th.BG_CARD)
    btn_row.pack(fill="x", padx=8, pady=(4, 10))
    btn_add = ttk.Button(btn_row, text="＋ 添加流", width=11)
    btn_add.pack(side="left", padx=2)
    btn_del = ttk.Button(btn_row, text="－ 删除", width=9)
    btn_del.pack(side="left", padx=2)
    ttk.Button(btn_row, text="全部启", width=8, command=lambda: (srv.start_all(), refresh_list())).pack(side="left", padx=2)

    right = tk.Frame(body, bg=th.BG)
    right.pack(side="left", fill="both", expand=True)

    # ---------- 右侧上部：配置区（Notebook 三个页签） ----------
    nb = ttk.Notebook(right)
    nb.pack(fill="both", expand=True, pady=(0, 6))

    # ===== 数据大屏主页（与 WEB 端同源同权限）=====
    dash = DV.DashboardView(nb, srv)
    nb.add(dash.widget(), text="  数据大屏  ")

    def labeled_entry(parent, row, label, var, width=20, col=0):
        tk.Label(parent, text=label, bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).grid(row=row, column=col, sticky="w", padx=8, pady=3)
        e = tk.Entry(parent, textvariable=var, width=width, bg=th.BG_ELEV, fg=th.FG,
                     insertbackground=th.CYAN, relief="flat")
        e.grid(row=row, column=col + 1, sticky="w", padx=4, pady=3)
        return e

    # ===== 输入页 =====
    p_in = tk.Frame(nb, bg=th.BG)
    nb.add(p_in, text="  输入源  ")
    card_in = th.card(p_in, "流标识 & 输入类型")
    card_in.pack(fill="x", padx=8, pady=6)
    v_app = tk.StringVar(value="live"); v_stream = tk.StringVar(value="ch1")
    labeled_entry(card_in, 0, "app", v_app, 12)
    labeled_entry(card_in, 0, "stream 流ID", v_stream, 14, col=2)
    v_source = tk.StringVar(value="test")
    tk.Label(card_in, text="输入类型", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).grid(row=1, column=0, sticky="w", padx=8, pady=3)
    cb_src = ttk.Combobox(card_in, textvariable=v_source, width=16, state="readonly",
                          values=["test", "capture", "screen", "camera", "ndi", "url"])
    cb_src.grid(row=1, column=1, sticky="w", padx=4, pady=3)

    card_src = th.card(p_in, "输入参数（按类型显示）")
    card_src.pack(fill="both", expand=True, padx=8, pady=6)
    v_url = tk.StringVar(value=""); v_camera_url = tk.StringVar(value="")
    v_vdevice = tk.StringVar(value=""); v_mic = tk.StringVar(value="")
    v_ndi_dev = tk.StringVar(value=""); v_ndi_audio = tk.StringVar(value="")
    v_brand = tk.StringVar(value="hikvision"); v_ip = tk.StringVar(value="")
    v_user = tk.StringVar(value="admin"); v_pwd = tk.StringVar(value="")
    v_rtspport = tk.StringVar(value="554"); v_chn = tk.StringVar(value="1")
    v_streamtype = tk.StringVar(value="main")
    v_screen_mode = tk.StringVar(value="desktop"); v_region = tk.StringVar(value="0,0,1280,720")
    v_window = tk.StringVar(value=""); v_screen_audio = tk.StringVar(value="none")
    rows_src = {}

    def add_src_row(key, r, label, var, width=30):
        lab = tk.Label(card_src, text=label, bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT)
        ent = tk.Entry(card_src, textvariable=var, width=width, bg=th.BG_ELEV, fg=th.FG,
                       insertbackground=th.CYAN, relief="flat")
        rows_src[key] = (lab, ent, r, label)

    add_src_row("url", 0, "拉流 URL (rtmp/rtsp/http/udp/srt/m3u8)", v_url, 40)
    add_src_row("camera_url", 1, "摄像头完整 URL (可空=按品牌生成)", v_camera_url, 40)
    add_src_row("brand", 2, "品牌", v_brand, 14)
    add_src_row("ip", 3, "摄像头 IP", v_ip, 20)
    add_src_row("user", 4, "用户名", v_user, 14)
    add_src_row("pwd", 5, "密码", v_pwd, 14)
    add_src_row("rtspport", 6, "RTSP 端口", v_rtspport, 10)
    add_src_row("chn", 7, "通道号", v_chn, 10)
    add_src_row("streamtype", 8, "码流 main/sub", v_streamtype, 10)
    add_src_row("vdevice", 9, "采集卡/摄像头 (dshow)", v_vdevice, 30)
    add_src_row("mic", 10, "麦克风 (dshow)", v_mic, 24)
    add_src_row("ndi_dev", 11, "NDI 源", v_ndi_dev, 24)
    add_src_row("ndi_audio", 12, "NDI 音频", v_ndi_audio, 20)
    add_src_row("screen_mode", 13, "屏幕模式 desktop/window/region", v_screen_mode, 16)
    add_src_row("region", 14, "区域 x,y,w,h", v_region, 20)
    add_src_row("window", 15, "窗口标题", v_window, 24)
    add_src_row("screen_audio", 16, "屏幕音频 (none=静音)", v_screen_audio, 20)

    btn_dev = ttk.Button(card_src, text="刷新本机设备", width=14)
    btn_dev.grid(row=17, column=0, sticky="w", padx=8, pady=6)
    btn_ndi = ttk.Button(card_src, text="扫描 NDI 源", width=14)
    btn_ndi.grid(row=17, column=1, sticky="w", padx=4, pady=6)

    def sync_source(*_):
        s = v_source.get()
        show = {
            "url": {"url"}, "camera": {"camera_url", "brand", "ip", "user", "pwd", "rtspport", "chn", "streamtype"},
            "capture": {"vdevice", "mic"}, "ndi": {"ndi_dev", "ndi_audio"},
            "screen": {"screen_mode", "region", "window", "screen_audio"},
            "test": set(),
        }.get(s, set())
        for key, (lab, ent, r, label) in rows_src.items():
            if key in show:
                lab.grid(row=r, column=0, sticky="w", padx=8, pady=3)
                ent.grid(row=r, column=1, sticky="w", padx=4, pady=3)
            else:
                lab.grid_forget(); ent.grid_forget()

    cb_src.bind("<<ComboboxSelected>>", sync_source)
    v_source.trace_add("write", sync_source)

    # ===== 输出页 =====
    p_out = tk.Frame(nb, bg=th.BG)
    nb.add(p_out, text="  输出协议  ")
    card_out = th.card(p_out, "协议输出（一次编码，多协议共享）")
    card_out.pack(fill="x", padx=8, pady=6)
    OUTS = [("multicast", "UDP 组播"), ("unicast", "UDP 单播"), ("flv", "HTTP-FLV / WS-FLV"),
            ("hls", "HLS"), ("rtmp", "RTMP 推流"), ("srt", "SRT 推流"),
            ("ndi", "NDI 发送"), ("record", "本地录制")]
    v_outs = {}
    for i, (k, lbl) in enumerate(OUTS):
        var = tk.BooleanVar(value=(k in ("multicast", "flv")))
        v_outs[k] = var
        tk.Checkbutton(card_out, text=lbl, variable=var, bg=th.BG_CARD, fg=th.FG,
                       selectcolor=th.BG_ELEV, activebackground=th.BG_CARD,
                       font=th.UI_FONT).grid(row=i // 4, column=i % 4, sticky="w", padx=10, pady=4)

    card_net = th.card(p_out, "组播 / 单播 目标")
    card_net.pack(fill="x", padx=8, pady=6)
    v_group = tk.StringVar(value="239.255.43.101"); v_uport = tk.StringVar(value="6001")
    v_unicast = tk.StringVar(value="127.0.0.1:6101"); v_iface = tk.StringVar(value=auto_iface_ip() or "")
    v_ttl = tk.StringVar(value="1")
    labeled_entry(card_net, 0, "组播组", v_group, 18)
    labeled_entry(card_net, 0, "组播端口", v_uport, 8, col=2)
    labeled_entry(card_net, 1, "单播目标 (逗号分隔 IP:端口)", v_unicast, 30)
    labeled_entry(card_net, 2, "网卡 IP", v_iface, 18)
    labeled_entry(card_net, 2, "TTL", v_ttl, 6, col=2)

    card_push = th.card(p_out, "推流 / NDI / 录制")
    card_push.pack(fill="x", padx=8, pady=6)
    v_rtmp = tk.StringVar(value=""); v_srt = tk.StringVar(value="")
    v_ndiname = tk.StringVar(value="AI-VOX3-CH1"); v_recpath = tk.StringVar(value="")
    labeled_entry(card_push, 0, "RTMP 推流地址", v_rtmp, 40)
    labeled_entry(card_push, 1, "SRT 推流地址", v_srt, 40)
    labeled_entry(card_push, 2, "NDI 源名称", v_ndiname, 24)
    labeled_entry(card_push, 2, "录制文件 (.ts)", v_recpath, 26, col=2)

    # ===== 编码页 =====
    p_enc = tk.Frame(nb, bg=th.BG)
    nb.add(p_enc, text="  编码参数  ")
    card_enc = th.card(p_enc, "视频 / 音频编码")
    card_enc.pack(fill="x", padx=8, pady=6)
    v_w = tk.StringVar(value="1280"); v_h = tk.StringVar(value="720")
    v_fps = tk.StringVar(value="25"); v_br = tk.StringVar(value="2000")
    v_vcodec = tk.StringVar(value="libx264")
    labeled_entry(card_enc, 0, "宽", v_w, 8)
    labeled_entry(card_enc, 0, "高", v_h, 8, col=2)
    labeled_entry(card_enc, 0, "帧率", v_fps, 8, col=4)
    labeled_entry(card_enc, 1, "视频码率 kbps", v_br, 10)
    tk.Label(card_enc, text="编码器", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT).grid(row=1, column=2, sticky="w", padx=8, pady=3)
    ttk.Combobox(card_enc, textvariable=v_vcodec, width=14, state="readonly",
                 values=["libx264", "h264_nvenc", "h264_qsv"]).grid(row=1, column=3, sticky="w", padx=4, pady=3)
    v_seconds = tk.StringVar(value="0")
    labeled_entry(card_enc, 2, "时长秒 (0=持续)", v_seconds, 10)

    # ---------- 右侧下部：控制按钮 + 拉流地址 ----------
    ctrl = tk.Frame(right, bg=th.BG_CARD)
    ctrl.pack(fill="x", pady=(0, 6))
    btn_start = ttk.Button(ctrl, text="▶ 启动本流", style="Accent.TButton", width=13)
    btn_start.pack(side="left", padx=6, pady=6)
    btn_stop = ttk.Button(ctrl, text="■ 停止本流", style="Danger.TButton", width=12)
    btn_stop.pack(side="left", padx=4, pady=6)
    btn_apply = ttk.Button(ctrl, text="应用配置", width=11)
    btn_apply.pack(side="left", padx=4, pady=6)
    lbl_state = tk.Label(ctrl, text="状态: 未运行", bg=th.BG_CARD, fg=th.FG_MUTED, font=th.UI_FONT_B)
    lbl_state.pack(side="left", padx=12)
    btn_urls = ttk.Button(ctrl, text="刷新拉流地址", width=13)
    btn_urls.pack(side="right", padx=6)

    card_url = th.card(right, "通用拉流地址（VLC / ffplay / OBS / 直播软件 / 网页播放器 可直接用）")
    card_url.pack(fill="x", pady=(0, 6))
    url_text = th.stat_text(card_url, height=7)
    url_text.pack(fill="x", padx=4, pady=4)

    # ---------- 底部：日志 ----------
    card_log = th.card(content, "服务器日志 / WebHook 事件")
    card_log.pack(fill="x")
    global txt
    txt = th.stat_text(card_log, height=8)
    txt.pack(fill="x", padx=4, pady=4)

    # ---------------------------------------------------------------- 逻辑
    def current_channel():
        i = selected["index"]
        return srv.channel_by_index(i) if i is not None else None

    def collect_cfg():
        return {
            "app": v_app.get().strip() or "live", "stream": v_stream.get().strip() or "ch1",
            "source": v_source.get(), "outputs": [k for k, var in v_outs.items() if var.get()],
            "url": v_url.get().strip(), "camera_url": v_camera_url.get().strip(),
            "brand": v_brand.get().strip(), "ip": v_ip.get().strip(), "user": v_user.get().strip(),
            "pwd": v_pwd.get().strip(), "rtsp_port": int(v_rtspport.get() or 554),
            "channel": int(v_chn.get() or 1), "stream_type": v_streamtype.get().strip(),
            "vdevice": v_vdevice.get().strip(), "mic": v_mic.get().strip(),
            "ndi_device": v_ndi_dev.get().strip(), "ndi_audio": v_ndi_audio.get().strip(),
            "screen_mode": v_screen_mode.get().strip(), "screen_region": v_region.get().strip(),
            "window_title": v_window.get().strip(), "screen_audio": v_screen_audio.get().strip(),
            "group": v_group.get().strip(), "port": int(v_uport.get() or 6001),
            "unicast": v_unicast.get().strip(), "iface": v_iface.get().strip(), "ttl": int(v_ttl.get() or 1),
            "rtmp_url": v_rtmp.get().strip(), "srt_url": v_srt.get().strip(),
            "ndi_name": v_ndiname.get().strip(), "record_path": v_recpath.get().strip(),
            "width": int(v_w.get() or 1280), "height": int(v_h.get() or 720),
            "fps": int(v_fps.get() or 25), "vbitrate": int(v_br.get() or 2000),
            "vcodec": v_vcodec.get(), "seconds": int(v_seconds.get() or 0),
            "ffmpeg": find_ffmpeg() or "", "realtime": True,
        }

    def fill_cfg(cfg):
        v_app.set(cfg.get("app", "live")); v_stream.set(cfg.get("stream", "ch1"))
        v_source.set(cfg.get("source", "test")); sync_source()
        for k, var in v_outs.items():
            var.set(k in cfg.get("outputs", []))
        v_url.set(cfg.get("url", "")); v_camera_url.set(cfg.get("camera_url", ""))
        v_brand.set(cfg.get("brand", "hikvision")); v_ip.set(cfg.get("ip", ""))
        v_user.set(cfg.get("user", "admin")); v_pwd.set(cfg.get("pwd", ""))
        v_rtspport.set(str(cfg.get("rtsp_port", 554))); v_chn.set(str(cfg.get("channel", 1)))
        v_streamtype.set(cfg.get("stream_type", "main"))
        v_vdevice.set(cfg.get("vdevice", "（无）")); v_mic.set(cfg.get("mic", "（无）"))
        v_ndi_dev.set(cfg.get("ndi_device", "（无）")); v_ndi_audio.set(cfg.get("ndi_audio", ""))
        v_screen_mode.set(cfg.get("screen_mode", "desktop")); v_region.set(cfg.get("screen_region", "0,0,1280,720"))
        v_window.set(cfg.get("window_title", "")); v_screen_audio.set(cfg.get("screen_audio", "none"))
        v_group.set(cfg.get("group", "239.255.43.101")); v_uport.set(str(cfg.get("port", 6001)))
        v_unicast.set(cfg.get("unicast", "127.0.0.1:6101")); v_iface.set(cfg.get("iface", ""))
        v_ttl.set(str(cfg.get("ttl", 1)))
        v_rtmp.set(cfg.get("rtmp_url", "")); v_srt.set(cfg.get("srt_url", ""))
        v_ndiname.set(cfg.get("ndi_name", "AI-VOX3")); v_recpath.set(cfg.get("record_path", ""))
        v_w.set(str(cfg.get("width", 1280))); v_h.set(str(cfg.get("height", 720)))
        v_fps.set(str(cfg.get("fps", 25))); v_br.set(str(cfg.get("vbitrate", 2000)))
        v_vcodec.set(cfg.get("vcodec", "libx264")); v_seconds.set(str(cfg.get("seconds", 0)))

    def refresh_list():
        listbox.delete(0, "end")
        for i, ch in enumerate(srv.channels):
            c = ch.cfg
            mark = "●" if ch.is_running() else "○"
            listbox.insert("end", " %s %s/%s  [%s]" % (mark, c.get("app", "live"), c.get("stream", "?"),
                                                        c.get("source", "test")))
            if ch.is_running():
                st = ch.stats()
                listbox.insert("end", "     %.2f MB/s  %d 包" % (st["mbps"], st["packets"]))
        if selected["index"] is not None and selected["index"] < len(srv.channels):
            listbox.selection_set(selected["index"])

    def refresh_urls():
        ch = current_channel()
        url_text.delete("1.0", "end")
        if not ch:
            return
        src = srv.registry.get(ch.cfg.get("app", "live"), ch.cfg.get("stream", "?"))
        if not src:
            return
        ip = srv.http_ip()
        lines = ["【服务端主动分发】", "  本流输出协议: " + ", ".join(ch.cfg.get("outputs", []))]
        if srv.api:
            lines.append("")
            lines.append("【通用播放器 / 直播软件 拉流地址】")
            for k, v in src.urls(ip).items():
                lines.append("  %-11s %s" % (k, v))
            lines.append("")
            lines.append("  网页播放器(jessibuca/h265web): 用 ws-flv 地址")
            lines.append("  OBS/VLC/ffplay: 用 http-flv / hls / udp 地址")
        else:
            lines.append("  请先启动服务器，再刷新拉流地址")
        url_text.insert("1.0", "\n".join(lines))

    dash_tick = {"n": 0}

    def tick():
        refresh_list()
        ch = current_channel()
        if ch:
            lbl_state.config(text="状态: %s" % ("● 运行中" if ch.is_running() else "○ 未运行"),
                             fg=th.GREEN if ch.is_running() else th.FG_MUTED)
        else:
            lbl_state.config(text="状态: 未选中流", fg=th.FG_MUTED)
        dash_tick["n"] += 1
        if dash_tick["n"] % 2 == 0:
            try:
                dash.refresh(srv.dashboard())
            except Exception:
                pass
        root.after(1000, tick)

    def on_select(_=None):
        sel = listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        # 跳过统计行（偶数索引为流行）
        ch_idx = idx // 2
        if ch_idx >= len(srv.channels):
            return
        selected["index"] = ch_idx
        ch = srv.channel_by_index(ch_idx)
        if ch:
            fill_cfg(ch.cfg)
            refresh_urls()

    # ---------------------------------------------------------------- 按钮命令
    def on_http():
        if srv.api:
            srv.stop_http()
            btn_http.config(text="▶ 启动服务器")
            lbl_srv.config(text="● 服务器未启动", fg=th.FG_MUTED)
            th.set_lamp(header, th.FG_MUTED)
        else:
            srv.http_port = int(v_port.get() or 8090)
            srv.hook.post_url = v_hook.get().strip()
            if srv.start_http():
                btn_http.config(text="■ 停止服务器")
                lbl_srv.config(text="● 服务器运行中 :%d" % srv.http_port, fg=th.GREEN)
                th.set_lamp(header, th.GREEN)
                log("管理页: http://127.0.0.1:%d/index/" % srv.http_port)

    def on_add():
        cfg = srv.default_channel(len(srv.channels) + 1)
        cfg["app"] = v_app.get().strip() or "live"
        # stream 唯一化
        base = cfg["stream"]; n = len(srv.channels) + 1
        while srv.registry.get(cfg["app"], cfg["stream"]):
            cfg["stream"] = "%s%d" % (base, n); n += 1
        ok, err = srv.add_channel(cfg, auto_start=False)
        if ok:
            selected["index"] = len(srv.channels) - 1
            fill_cfg(cfg)
            refresh_list()
            listbox.selection_set(selected["index"] * 2)
            log("已添加流 %s/%s" % (cfg["app"], cfg["stream"]))
        else:
            messagebox.showerror("错误", err)

    def on_del():
        ch = current_channel()
        if not ch:
            return
        key = ch.cfg.get("app", "live") + "/" + ch.cfg.get("stream", "?")
        if messagebox.askyesno("确认", "删除流 %s ?" % key):
            srv.del_channel(key)
            selected["index"] = None
            refresh_list()

    def on_start():
        ch = current_channel()
        if not ch:
            messagebox.showwarning("提示", "请先选择一条流")
            return
        # 未启动服务器则自动启动
        if not srv.api:
            srv.http_port = int(v_port.get() or 8090)
            srv.start_http()
            btn_http.config(text="■ 停止服务器")
            lbl_srv.config(text="● 服务器运行中 :%d" % srv.http_port, fg=th.GREEN)
            th.set_lamp(header, th.GREEN)
        ch.cfg.update(collect_cfg())
        ch.start()
        refresh_urls()

    def on_stop():
        ch = current_channel()
        if ch:
            ch.stop()

    def on_apply():
        ch = current_channel()
        if not ch:
            return
        ch.cfg.update(collect_cfg())
        log("已应用配置到 %s/%s（下次启动生效）" % (ch.cfg.get("app"), ch.cfg.get("stream")))
        refresh_urls()

    def on_save():
        if srv.save_config(CONFIG_FILE):
            log("配置已保存: " + CONFIG_FILE)
        else:
            messagebox.showerror("错误", "保存失败")

    def on_load():
        if srv.load_config(CONFIG_FILE):
            selected["index"] = None
            refresh_list()
            log("配置已加载")
        else:
            messagebox.showwarning("提示", "无配置文件或读取失败")

    def on_devices():
        try:
            from audio_devices import mme_devices
            devs = mme_devices()
            v = devs.get("video", [])
            a = devs.get("audio_in", [])
            txt.insert("end", "[设备] 视频输入 %d / 音频输入 %d\n" % (len(v), len(a)))
            for d in v[:20]:
                txt.insert("end", "   video: %s\n" % d)
            txt.see("end")
        except Exception as e:
            log("[设备] 枚举失败: " + str(e))

    def on_ndi():
        try:
            import ndi_bridge as N
            srcs = N.discover_sources(1.5)
            txt.insert("end", "[NDI] 发现 %d 个源:\n" % len(srcs))
            for s in srcs:
                txt.insert("end", "   " + s + "\n")
            txt.see("end")
            if srcs:
                v_ndi_dev.set(srcs[0])
        except Exception as e:
            log("[NDI] 扫描失败: " + str(e))

    def on_close():
        try:
            srv.stop_all()
            srv.stop_http()
        except Exception:
            pass
        root.destroy()

    btn_http.config(command=on_http)
    btn_add.config(command=on_add)
    btn_del.config(command=on_del)
    btn_start.config(command=on_start)
    btn_stop.config(command=on_stop)
    btn_apply.config(command=on_apply)
    btn_save.config(command=on_save)
    btn_load.config(command=on_load)
    btn_urls.config(command=refresh_urls)
    btn_dev.config(command=on_devices)
    btn_ndi.config(command=on_ndi)
    listbox.bind("<<ListboxSelect>>", on_select)

    # 默认添加一个流
    cfg0 = srv.default_channel(1)
    srv.add_channel(cfg0, auto_start=False)
    selected["index"] = 0
    fill_cfg(cfg0)
    refresh_list()
    log("AI-VOX3 MediaServer v%s 就绪（参照 ZLMediaKit / SRS 架构）" % Z.VERSION)
    log("提示：数据大屏为默认主页；启动服务器后浏览器打开 http://127.0.0.1:%d/index/ 可WEB管理（同权限）" % srv.http_port)
    nb.select(0)
    try:
        dash.refresh(srv.dashboard())
    except Exception:
        pass
    tick()
    root.mainloop()


if __name__ == "__main__":
    run_gui()
