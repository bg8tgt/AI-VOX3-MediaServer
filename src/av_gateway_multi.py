#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
av_gateway_multi.py —— AI-VOX3 多路多通道音视频采集转发服务器 v4 主程序

定位：完整的多路采集转发服务器。每个通道独立选择输入源（测试/本机采集卡HDMI/
屏幕/网络摄像头/NDI/URL）× 输出组合（组播/单播/HLS/HTTP-FLV/RTMP/SRT/NDI/录制），
多路可并发运行、自由组合抓发，配置可保存/加载。

运行：python av_gateway_multi.py
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_theme
import camera_presets
from av_server import find_ffmpeg, find_ffplay, auto_iface_ip, dshow_devices
from av_gateway import INPUTS, OUTPUTS, StreamGateway
from channel_manager import ChannelManager, default_channel

APP_TITLE = "AI-VOX3 多路音视频采集转发服务器"
CREATE_NO_WINDOW = 0x08000000


def run_gui():
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog

    ff = find_ffmpeg()
    root = tk.Tk()
    header, content = ui_theme.setup(root, APP_TITLE,
        "多路多通道 · 采集/转发一体 · 摄像头/NDI/采集卡/屏幕/单播组播自由组合",
        "1180x820", (1080, 720))
    if not ff:
        messagebox.showwarning(APP_TITLE, "未找到 ffmpeg，部分输入/输出不可用。请安装或放到程序目录。")

    devs = dshow_devices(ff) if ff else []
    cams = [n for k, n in devs if k == "video"]
    mics = [n for k, n in devs if k == "audio"]

    mgr = ChannelManager(on_log=lambda s: log(s))
    log_widgets = [None]

    # ================= 左侧：通道列表 =================
    left = tk.Frame(content, bg=ui_theme.BG_CARD, width=210)
    left.pack(side="left", fill="y", padx=(0, 8), pady=2)
    left.pack_propagate(False)
    tk.Label(left, text="通道列表", bg=ui_theme.BG_CARD, fg=ui_theme.CYAN,
             font=ui_theme.UI_FONT_B).pack(anchor="w", padx=8, pady=(8, 4))
    listbox = tk.Listbox(left, bg="#070b14", fg=ui_theme.FG, selectbackground="#0e7490",
                         font=ui_theme.UI_FONT, height=18, bd=0, highlightthickness=0)
    listbox.pack(fill="both", expand=True, padx=6, pady=4)
    btn_row = tk.Frame(left, bg=ui_theme.BG_CARD); btn_row.pack(fill="x", padx=6, pady=4)
    ttk.Button(btn_row, text="+ 添加", width=8).pack(side="left", padx=2)
    ttk.Button(btn_row, text="- 删除", width=8).pack(side="left", padx=2)

    # ================= 右侧：配置区 =================
    right = tk.Frame(content, bg=ui_theme.BG)
    right.pack(side="left", fill="both", expand=True)

    # 通道名 + 全局控制
    top = tk.Frame(right, bg=ui_theme.BG); top.pack(fill="x", pady=(2, 6))
    v_name = tk.StringVar(value="通道 1")
    tk.Label(top, text="通道名称", bg=ui_theme.BG, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(2, 4))
    e_name = ttk.Entry(top, textvariable=v_name, width=16); e_name.pack(side="left", padx=2)
    btn_ch_start = ttk.Button(top, text="▶ 启动本路", style="Accent.TButton", width=12)
    btn_ch_start.pack(side="left", padx=(12, 4))
    btn_ch_stop = ttk.Button(top, text="■ 停止本路", state="disabled", width=11)
    btn_ch_stop.pack(side="left", padx=2)
    btn_all_start = ttk.Button(top, text="▶▶ 启动全部", width=12)
    btn_all_start.pack(side="left", padx=(12, 4))
    btn_all_stop = ttk.Button(top, text="■■ 停止全部", width=12)
    btn_all_stop.pack(side="left", padx=2)
    btn_save = ttk.Button(top, text="保存配置", width=10)
    btn_save.pack(side="left", padx=(12, 2))
    btn_load = ttk.Button(top, text="加载配置", width=10)
    btn_load.pack(side="left", padx=2)
    lbl_chstat = tk.Label(top, text="就绪", bg=ui_theme.BG, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT)
    lbl_chstat.pack(side="left", padx=10)

    # 输入源
    f0 = ui_theme.card(right, "① 输入源（Ingest）—— 每路独立选择")
    f0.pack(fill="x", pady=(0, 5))
    v_src = tk.StringVar(value="test")
    for i, (val, txt) in enumerate(INPUTS):
        ttk.Radiobutton(f0, text=txt, variable=v_src, value=val).grid(row=0, column=i, sticky="w", padx=(4, 8), pady=3)

    r_cap = tk.Frame(f0, bg=ui_theme.BG_CARD); r_cap.grid(row=1, column=0, columnspan=6, sticky="ew", padx=4, pady=2)
    v_dev = tk.StringVar(value="（无）"); v_cam = tk.StringVar(value="（无）"); v_mic = tk.StringVar(value="（无）")
    tk.Label(r_cap, text="采集卡/HDMI", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(4, 2))
    ttk.Combobox(r_cap, textvariable=v_dev, values=["（无）"] + cams, width=20, state="readonly").pack(side="left", padx=2)
    tk.Label(r_cap, text="摄像头", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(8, 2))
    ttk.Combobox(r_cap, textvariable=v_cam, values=["（无）"] + cams, width=20, state="readonly").pack(side="left", padx=2)
    tk.Label(r_cap, text="麦克风", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(8, 2))
    ttk.Combobox(r_cap, textvariable=v_mic, values=["（无）"] + mics, width=20, state="readonly").pack(side="left", padx=2)

    r_scr = tk.Frame(f0, bg=ui_theme.BG_CARD); r_scr.grid(row=2, column=0, columnspan=6, sticky="ew", padx=4, pady=2)
    v_scrmode = tk.StringVar(value="desktop")
    for val, txt in [("desktop", "全屏"), ("window", "窗口"), ("region", "区域")]:
        ttk.Radiobutton(r_scr, text=txt, variable=v_scrmode, value=val).pack(side="left", padx=(4, 2))
    v_title = tk.StringVar(value=""); v_region = tk.StringVar(value="0,0,1280,720")
    tk.Label(r_scr, text="标题", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(8, 2))
    ttk.Entry(r_scr, textvariable=v_title, width=14).pack(side="left", padx=2)
    tk.Label(r_scr, text="区域", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(8, 2))
    ttk.Entry(r_scr, textvariable=v_region, width=16).pack(side="left", padx=2)
    v_scraudio = tk.StringVar(value="none")
    ttk.Combobox(r_scr, textvariable=v_scraudio, values=["none"] + mics, width=16, state="readonly").pack(side="left", padx=(8, 2))

    r_cam = tk.Frame(f0, bg=ui_theme.BG_CARD); r_cam.grid(row=3, column=0, columnspan=6, sticky="ew", padx=4, pady=2)
    v_brand = tk.StringVar(value="hikvision"); v_ip = tk.StringVar(value="")
    v_user = tk.StringVar(value="admin"); v_pwd = tk.StringVar(value="")
    v_rtspport = tk.StringVar(value="554"); v_ch = tk.StringVar(value="1"); v_stream = tk.StringVar(value="main")
    v_useipc = tk.BooleanVar(value=False)
    tk.Label(r_cam, text="品牌", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(4, 2))
    ttk.Combobox(r_cam, textvariable=v_brand, values=list(camera_presets.PRESETS.keys()), width=11, state="readonly").pack(side="left", padx=2)
    for lab, var, w, show in [("IP", v_ip, 13, None), ("用户", v_user, 8, None), ("密码", v_pwd, 8, "*"),
                              ("RTSP口", v_rtspport, 6, None), ("通道", v_ch, 4, None)]:
        tk.Label(r_cam, text=lab, bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(5, 2))
        ttk.Entry(r_cam, textvariable=var, width=w, show=show).pack(side="left", padx=2)
    ttk.Combobox(r_cam, textvariable=v_stream, values=["main", "sub"], width=5, state="readonly").pack(side="left", padx=2)
    ttk.Checkbutton(r_cam, text="IPC直连", variable=v_useipc).pack(side="left", padx=(5, 2))
    lbl_camurl = tk.Label(r_cam, text="", bg=ui_theme.BG_CARD, fg=ui_theme.CYAN, font=ui_theme.MONO_SM, anchor="w")
    lbl_camurl.pack(side="left", padx=(6, 2), fill="x", expand=True)

    r_net = tk.Frame(f0, bg=ui_theme.BG_CARD); r_net.grid(row=4, column=0, columnspan=6, sticky="ew", padx=4, pady=2)
    v_ndidev = tk.StringVar(value="（无）")
    tk.Label(r_net, text="NDI源", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(4, 2))
    cb_ndi = ttk.Combobox(r_net, textvariable=v_ndidev, values=["（无）"], width=26, state="readonly"); cb_ndi.pack(side="left", padx=2)
    def refresh_ndi():
        try:
            import ndi_bridge as N
            if not N.load_dll():
                messagebox.showinfo(APP_TITLE, "未检测到 NDI Runtime"); return
            srcs = N.discover_sources(2.0)
            cb_ndi.config(values=["（无）"] + srcs)
            if srcs: v_ndidev.set(srcs[0])
            log("[NDI] 发现 %d 个源" % len(srcs))
        except Exception as e:
            messagebox.showerror(APP_TITLE, "NDI 发现失败: " + str(e))
    ttk.Button(r_net, text="刷新NDI", command=refresh_ndi, width=9).pack(side="left", padx=2)
    v_url = tk.StringVar(value="rtmp://127.0.0.1/live/stream")
    tk.Label(r_net, text="拉流URL", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(8, 2))
    ttk.Entry(r_net, textvariable=v_url, width=38).pack(side="left", padx=2, fill="x", expand=True)

    # 输出
    f1 = ui_theme.card(right, "② 分发输出（Delivery）—— 一次编码，多协议桥接（可多选）")
    f1.pack(fill="x", pady=(0, 5))
    v_out = {}
    for i, (key, txt) in enumerate(OUTPUTS):
        v_out[key] = tk.BooleanVar(value=(key == "multicast"))
        ttk.Checkbutton(f1, text=txt, variable=v_out[key]).grid(row=0, column=i % 4, sticky="w", padx=(4, 6), pady=3)
    g1 = tk.Frame(f1, bg=ui_theme.BG_CARD); g1.grid(row=1, column=0, columnspan=8, sticky="ew", padx=4, pady=2)
    v_group = tk.StringVar(value="239.255.43.101"); v_port = tk.StringVar(value="6001")
    v_uni = tk.StringVar(value="127.0.0.1:6002"); v_iface = tk.StringVar(value=auto_iface_ip())
    for lab, var, w in [("组播地址", v_group, 17), ("端口", v_port, 7),
                        ("单播目标(逗号)", v_uni, 24), ("本机网卡IP", v_iface, 14)]:
        tk.Label(g1, text=lab, bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(6, 2))
        ttk.Entry(g1, textvariable=var, width=w).pack(side="left", padx=2)
    g2 = tk.Frame(f1, bg=ui_theme.BG_CARD); g2.grid(row=2, column=0, columnspan=8, sticky="ew", padx=4, pady=2)
    v_rtmp = tk.StringVar(value=""); v_srt = tk.StringVar(value=""); v_ndiname = tk.StringVar(value="AI-VOX3-CH1")
    v_hlsport = tk.StringVar(value="8089"); v_flvport = tk.StringVar(value="8092")
    for lab, var, w in [("RTMP目标", v_rtmp, 28), ("SRT目标", v_srt, 26), ("NDI源名", v_ndiname, 13),
                        ("HLS口", v_hlsport, 6), ("FLV口", v_flvport, 6)]:
        tk.Label(g2, text=lab, bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(6, 2))
        ttk.Entry(g2, textvariable=var, width=w).pack(side="left", padx=2)

    # 编码 + 地址
    f2 = ui_theme.card(right, "③ 编码参数 / 播放器拉流地址")
    f2.pack(fill="x", pady=(0, 5))
    g3 = tk.Frame(f2, bg=ui_theme.BG_CARD); g3.pack(fill="x", padx=4, pady=3)
    v_w = tk.StringVar(value="1280"); v_h = tk.StringVar(value="720"); v_fps = tk.StringVar(value="25")
    v_br = tk.StringVar(value="2000"); v_vcodec = tk.StringVar(value="libx264"); v_seconds = tk.StringVar(value="0")
    for lab, var, w in [("宽", v_w, 6), ("高", v_h, 6), ("帧率", v_fps, 6), ("码率kbps", v_br, 8), ("时长秒", v_seconds, 7)]:
        tk.Label(g3, text=lab, bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(6, 2))
        ttk.Entry(g3, textvariable=var, width=w).pack(side="left", padx=2)
    ttk.Combobox(g3, textvariable=v_vcodec, values=["libx264", "h264_nvenc", "h264_qsv"], width=12, state="readonly").pack(side="left", padx=(8, 2))
    v_rec = tk.BooleanVar(value=False); v_recpath = tk.StringVar(value="")
    ttk.Checkbutton(g3, text="录制", variable=v_rec).pack(side="left", padx=(8, 2))
    ttk.Entry(g3, textvariable=v_recpath, width=26).pack(side="left", padx=2)
    lbl_addr = tk.Label(f2, text="播放器地址：", bg=ui_theme.BG_CARD, fg=ui_theme.GREEN,
                        font=ui_theme.MONO_SM, anchor="w", justify="left")
    lbl_addr.pack(fill="x", padx=6, pady=3)

    # 日志
    f4 = ui_theme.card(right, "运行日志 / 各通道实时状态")
    f4.pack(fill="both", expand=True)
    txt_log = ui_theme.stat_text(f4, height=7); txt_log.pack(fill="both", expand=True, padx=2, pady=2)

    # ================= 逻辑 =================
    def log(msg):
        try:
            txt_log.insert("end", msg + "\n"); txt_log.see("end")
        except Exception:
            pass
    log_widgets[0] = log

    current = [0]

    def vars_to_cfg():
        outs = [k for k, var in v_out.items() if var.get()]
        return dict(
            name=v_name.get() or "通道", ffmpeg=ff or find_ffmpeg() or "",
            source=v_src.get(), outputs=outs,
            group=v_group.get().strip(), port=int(v_port.get() or 6001),
            unicast=v_uni.get().strip(), iface=v_iface.get().strip() or auto_iface_ip(), ttl=1,
            camera=v_cam.get(), mic=v_mic.get(), vdevice=v_dev.get(),
            screen_mode=v_scrmode.get(), window_title=v_title.get(), screen_region=v_region.get(),
            screen_audio=v_scraudio.get(),
            brand=v_brand.get(), ip=v_ip.get(), user=v_user.get(), pwd=v_pwd.get(),
            rtsp_port=int(v_rtspport.get() or 554), channel=int(v_ch.get() or 1),
            stream=v_stream.get(), use_ipc=v_useipc.get(),
            ndi_device=v_ndidev.get(), ndi_audio="", url=v_url.get().strip(),
            width=int(v_w.get() or 1280), height=int(v_h.get() or 720), fps=int(v_fps.get() or 25),
            vbitrate=int(v_br.get() or 2000), vcodec=v_vcodec.get(), seconds=int(v_seconds.get() or 0),
            hls_port=int(v_hlsport.get() or 8089), flv_port=int(v_flvport.get() or 8092),
            rtmp_url=v_rtmp.get().strip(), srt_url=v_srt.get().strip(), ndi_name=v_ndiname.get().strip(),
            record_path=v_recpath.get().strip() if v_rec.get() else "", realtime=True,
        )

    def cfg_to_vars(cfg):
        v_name.set(cfg.get("name", "通道"))
        v_src.set(cfg.get("source", "test"))
        for k, var in v_out.items():
            var.set(k in cfg.get("outputs", []))
        v_group.set(cfg.get("group", "239.255.43.101")); v_port.set(str(cfg.get("port", 6001)))
        v_uni.set(cfg.get("unicast", "127.0.0.1:6002")); v_iface.set(cfg.get("iface", auto_iface_ip()))
        v_dev.set(cfg.get("vdevice", "（无）")); v_cam.set(cfg.get("camera", "（无）")); v_mic.set(cfg.get("mic", "（无）"))
        v_scrmode.set(cfg.get("screen_mode", "desktop")); v_title.set(cfg.get("window_title", ""))
        v_region.set(cfg.get("screen_region", "0,0,1280,720")); v_scraudio.set(cfg.get("screen_audio", "none"))
        v_brand.set(cfg.get("brand", "hikvision")); v_ip.set(cfg.get("ip", "")); v_user.set(cfg.get("user", "admin"))
        v_pwd.set(cfg.get("pwd", "")); v_rtspport.set(str(cfg.get("rtsp_port", 554)))
        v_ch.set(str(cfg.get("channel", 1))); v_stream.set(cfg.get("stream", "main")); v_useipc.set(cfg.get("use_ipc", False))
        v_ndidev.set(cfg.get("ndi_device", "（无）")); v_url.set(cfg.get("url", ""))
        v_w.set(str(cfg.get("width", 1280))); v_h.set(str(cfg.get("height", 720))); v_fps.set(str(cfg.get("fps", 25)))
        v_br.set(str(cfg.get("vbitrate", 2000))); v_vcodec.set(cfg.get("vcodec", "libx264")); v_seconds.set(str(cfg.get("seconds", 0)))
        v_hlsport.set(str(cfg.get("hls_port", 8089))); v_flvport.set(str(cfg.get("flv_port", 8092)))
        v_rtmp.set(cfg.get("rtmp_url", "")); v_srt.set(cfg.get("srt_url", "")); v_ndiname.set(cfg.get("ndi_name", "AI-VOX3-CH1"))
        rec = cfg.get("record_path", "")
        v_rec.set(bool(rec)); v_recpath.set(rec or "")

    def refresh_list():
        listbox.delete(0, "end")
        for i, ch in enumerate(mgr.channels):
            flag = "●" if ch.is_running() else "○"
            listbox.insert("end", " %s %s  [%s]" % (flag, ch.cfg.get("name"), ch.cfg.get("source")))
        if mgr.channels:
            listbox.selection_clear(0, "end"); listbox.selection_set(current[0])

    def on_select(_=None):
        sel = listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        # 保存当前编辑到旧通道
        if 0 <= current[0] < len(mgr.channels) and current[0] != idx:
            mgr.channels[current[0]].cfg.update(vars_to_cfg())
        current[0] = idx
        cfg_to_vars(mgr.channels[idx].cfg)
        update_camurl(); update_addr()
        upd_ch_buttons()

    def upd_ch_buttons():
        if 0 <= current[0] < len(mgr.channels):
            running = mgr.channels[current[0]].is_running()
            btn_ch_start.config(state="disabled" if running else "normal")
            btn_ch_stop.config(state="normal" if running else "disabled")
            lbl_chstat.config(text="本路运行中" if running else "本路已停止",
                              fg=ui_theme.GREEN if running else ui_theme.FG_MUTED)

    def on_add():
        if 0 <= current[0] < len(mgr.channels):
            mgr.channels[current[0]].cfg.update(vars_to_cfg())
        idx = len(mgr.channels)
        mgr.add(default_channel(idx + 1, ff or ""))
        current[0] = idx
        cfg_to_vars(mgr.channels[idx].cfg)
        refresh_list(); update_camurl(); update_addr(); upd_ch_buttons()
        log("已添加 " + mgr.channels[idx].cfg["name"])

    def on_remove():
        if len(mgr.channels) <= 1:
            messagebox.showinfo(APP_TITLE, "至少保留一个通道"); return
        idx = current[0]
        mgr.channels[idx].stop()
        mgr.remove(idx)
        current[0] = max(0, idx - 1)
        cfg_to_vars(mgr.channels[current[0]].cfg)
        refresh_list(); update_camurl(); update_addr(); upd_ch_buttons()

    def on_ch_start():
        if not (0 <= current[0] < len(mgr.channels)): return
        ch = mgr.channels[current[0]]
        cfg = vars_to_cfg(); ch.cfg.update(cfg)
        try:
            ch.start()
        except Exception as e:
            messagebox.showerror(APP_TITLE, "启动失败: " + str(e)); return
        log("[%s] 已启动 源=%s 输出=%s" % (cfg["name"], cfg["source"], ",".join(cfg["outputs"])))
        ui_theme.set_lamp(header, ui_theme.GREEN)
        refresh_list(); upd_ch_buttons()

    def on_ch_stop():
        if not (0 <= current[0] < len(mgr.channels)): return
        ch = mgr.channels[current[0]]
        ch.stop()
        log("[%s] 已停止" % ch.cfg["name"])
        if not any(c.is_running() for c in mgr.channels):
            ui_theme.set_lamp(header, ui_theme.FG_MUTED)
        refresh_list(); upd_ch_buttons()

    def on_all_start():
        if 0 <= current[0] < len(mgr.channels):
            mgr.channels[current[0]].cfg.update(vars_to_cfg())
        mgr.start_all()
        log("已启动全部启用通道"); ui_theme.set_lamp(header, ui_theme.GREEN)
        refresh_list(); upd_ch_buttons()

    def on_all_stop():
        mgr.stop_all()
        log("已停止全部通道"); ui_theme.set_lamp(header, ui_theme.FG_MUTED)
        refresh_list(); upd_ch_buttons()

    def on_save():
        if 0 <= current[0] < len(mgr.channels):
            mgr.channels[current[0]].cfg.update(vars_to_cfg())
        path = filedialog.asksaveasfilename(defaultextension=".json", initialfile="aivox3_channels.json",
                                            filetypes=[("JSON", "*.json")])
        if path and mgr.save(path):
            log("配置已保存: " + path)

    def on_load():
        path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if not path: return
        if mgr.load(path):
            current[0] = 0
            cfg_to_vars(mgr.channels[0].cfg)
            refresh_list(); update_camurl(); update_addr(); upd_ch_buttons()
            log("配置已加载: " + path)

    def update_camurl(*_):
        try:
            u = camera_presets.build_url(brand=v_brand.get(), ip=v_ip.get() or "<IP>",
                user=v_user.get(), pwd=v_pwd.get(), port=int(v_rtspport.get() or 554),
                channel=int(v_ch.get() or 1), stream=v_stream.get(), use_ipc=v_useipc.get())
            lbl_camurl.config(text=u.replace(v_pwd.get(), "***" if v_pwd.get() else ""))
        except Exception:
            pass

    def update_addr(*_):
        ip = auto_iface_ip(); lines = []
        if v_out["multicast"].get():
            lines.append("组播 VLC/ffplay: udp://@%s:%s" % (v_group.get(), v_port.get()))
        if v_out["unicast"].get():
            for spec in v_uni.get().split(","):
                if spec.strip(): lines.append("单播绑定: %s" % spec.strip())
        if v_out["hls"].get(): lines.append("HLS: http://%s:%s/live.m3u8" % (ip, v_hlsport.get()))
        if v_out["flv"].get(): lines.append("HTTP-FLV: http://%s:%s/live.flv" % (ip, v_flvport.get()))
        if v_out["rtmp"].get(): lines.append("RTMP → %s" % v_rtmp.get())
        if v_out["srt"].get(): lines.append("SRT → %s" % v_srt.get())
        if v_out["ndi"].get(): lines.append("NDI 源名: %s" % v_ndiname.get())
        if v_out["record"].get(): lines.append("录制 → %s" % v_recpath.get())
        lbl_addr.config(text="播放器地址：\n" + ("\n".join(lines) if lines else "（未勾选输出）"))

    for var in (v_brand, v_ip, v_user, v_pwd, v_rtspport, v_ch, v_stream, v_useipc):
        var.trace_add("write", update_camurl)
    for var in list(v_out.values()) + [v_group, v_port, v_uni, v_hlsport, v_flvport, v_rtmp, v_srt, v_ndiname, v_recpath]:
        var.trace_add("write", update_addr)

    # 绑定按钮
    btn_row.winfo_children()[0].config(command=on_add)
    btn_row.winfo_children()[1].config(command=on_remove)
    btn_ch_start.config(command=on_ch_start); btn_ch_stop.config(command=on_ch_stop)
    btn_all_start.config(command=on_all_start); btn_all_stop.config(command=on_all_stop)
    btn_save.config(command=on_save); btn_load.config(command=on_load)
    listbox.bind("<<ListboxSelect>>", on_select)

    # 初始化
    mgr.add(default_channel(1, ff or ""))
    cfg_to_vars(mgr.channels[0].cfg)
    refresh_list(); update_camurl(); update_addr(); upd_ch_buttons()

    def tick():
        # 更新列表运行状态（不打断选择）
        for i, ch in enumerate(mgr.channels):
            st = ch.stats()
            txt = " %s %s  [%s]" % ("●" if ch.is_running() else "○", ch.cfg.get("name"), ch.cfg.get("source"))
            if ch.is_running():
                txt += " %.1fMbps/%d包" % (st["mbps"], st["packets"])
            first = listbox.get(i) if i < listbox.size() else ""
            if (("●" in first) != ch.is_running()) or (ch.is_running() and "Mbps" not in first):
                listbox.delete(i); listbox.insert(i, txt)
        if 0 <= current[0] < len(mgr.channels) and mgr.channels[current[0]].is_running():
            st = mgr.channels[current[0]].stats()
            lbl_chstat.config(text="%.0fs %.2fMbps %.1fMB %d包" %
                              (st["seconds"], st["mbps"], st["mb"], st["packets"]), fg=ui_theme.GREEN)
        root.after(600, tick)
    root.after(600, tick)

    def on_close():
        mgr.stop_all()
        root.destroy()
    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


if __name__ == "__main__":
    run_gui()
