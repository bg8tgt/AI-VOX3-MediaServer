#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
av_server.py —— AI-VOX3 音视频流媒体服务端 v3

参考 SRS 架构：一路输入 → 多协议分发。纯标准库 + ffmpeg 作为流引擎。

输入源（--source）：
  test     内置测试流：1kHz 音频 + SMPTE 彩条视频（无需任何硬件，解决"1K 测试不支持发流"）
  capture  本机摄像头 + 麦克风（dshow）
  pull     网络拉流：rtmp:// / rtsp:// / http(s):// / udp:// / HLS m3u8

输出模式（--mode）：
  multicast  仅组播     udp://239.255.43.100:6000
  unicast    仅单播     udp://<目标IP>:<端口>（可多个，逗号分隔）
  both       组播+单播同时
  （无论哪种模式，都可选同时开启 HLS 拉流输出）

核心：ffmpeg 只编码一次，把 MPEG-TS 写到 stdout 管道；本程序读 TS 字节流，
      用 UDP socket 分发到组播/单播目标 —— "一次编码，多路分发"，比 ffmpeg tee 稳定。

用法：
  python av_server.py --list-devices
  python av_server.py --source test --mode both --seconds 30 --record out.ts
  python av_server.py --source capture --camera "OBS Virtual Camera" --mode multicast
  python av_server.py --source pull --url rtmp://192.168.1.9/live/stream --mode both
  python av_server.py            # 无参数启动科技风 GUI
"""
import argparse
import ctypes
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_theme

APP_TITLE = "AI-VOX3 流媒体服务端"
DEFAULT_GROUP = "239.255.43.100"
DEFAULT_PORT = 6000
DEFAULT_UNICAST = "127.0.0.1:6001"
DEFAULT_HLS_PORT = 8088
FFMPEG_HINTS = [
    "ffmpeg",  # PATH
]


# ============================================================================= ffmpeg 探测
def app_dirs():
    """返回「程序自身所在目录」候选：安装目录 / onefile 解包目录 / 源码目录。

    换机安装后 ffmpeg 由安装包释放到 exe 同目录，必须优先从这里找；
    PyInstaller onefile 下 __file__ 位于临时解包目录，所以两者都要看。
    """
    dirs = []
    for p in (getattr(sys, "_MEIPASS", ""),
              os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) else "",
              os.path.dirname(os.path.abspath(__file__))):
        if p and p not in dirs:
            dirs.append(p)
    return dirs


def find_ffmpeg():
    """按 程序目录 → PATH → 已知本机路径 → 常见安装目录 探测 ffmpeg.exe。

    v10.2：程序目录优先。安装包会把 ffmpeg.exe 释放到安装目录，机器上
    没装 ffmpeg、PATH 里也没有时，这一条是唯一能命中的路径。
    """
    cands = []
    for base in app_dirs():
        cands += [os.path.join(base, "ffmpeg.exe"),
                  os.path.join(base, "ffmpeg", "bin", "ffmpeg.exe"),
                  os.path.join(base, "bin", "ffmpeg.exe")]
    p = shutil.which("ffmpeg")
    if p:
        cands.append(p)
    # 本机已安装的两个版本（D 盘）
    import glob
    for pat in [r"D:\迅雷下载\ffmpeg-*\bin\ffmpeg.exe",
                r"C:\ffmpeg\bin\ffmpeg.exe", r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
                r"C:\tools\ffmpeg\bin\ffmpeg.exe",
                os.path.expanduser(r"~\scoop\apps\ffmpeg\current\bin\ffmpeg.exe")]:
        cands += sorted(glob.glob(pat), reverse=True)
    for c in cands:
        if c and os.path.isfile(c):
            try:
                r = subprocess.run([c, "-version"], stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, timeout=5,
                                   creationflags=0x08000000)
                if r.returncode == 0 and b"ffmpeg version" in r.stdout:
                    return c
            except Exception:
                pass
    return None


def find_ffplay(ffmpeg_path=None):
    """探测 ffplay.exe（本地全帧率预览用）。

    v10.3：安装包会把 ffmpeg.exe / ffplay.exe 一起释放到程序目录。原实现只在
    PATH 里找，导致换机安装后点「播放」弹「未找到 ffplay / VLC」。
    这里与 find_ffmpeg 保持同一套优先级：程序目录 → ffmpeg 同目录 → PATH。
    """
    cands = []
    for base in app_dirs():
        cands += [os.path.join(base, "ffplay.exe"),
                  os.path.join(base, "ffmpeg", "bin", "ffplay.exe"),
                  os.path.join(base, "bin", "ffplay.exe")]
    if ffmpeg_path:
        cands.append(os.path.join(os.path.dirname(ffmpeg_path), "ffplay.exe"))
    p = shutil.which("ffplay")
    if p:
        cands.append(p)
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def auto_iface_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "0.0.0.0"
    finally:
        s.close()


def dshow_devices(ffmpeg_path):
    """枚举 dshow 摄像头/麦克风，返回 [(kind, name)]。"""
    out = []
    if not ffmpeg_path:
        return out
    try:
        r = subprocess.run([ffmpeg_path, "-hide_banner", "-list_devices", "true",
                            "-f", "dshow", "-i", "dummy"],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10,
                           creationflags=0x08000000)
        text = r.stdout.decode("utf-8", "replace")
        cur = None
        for line in text.splitlines():
            if "DirectShow video devices" in line:
                cur = "video"
            elif "DirectShow audio devices" in line:
                cur = "audio"
            m = re.search(r'"([^"]+)"\s*\((video|audio)\)', line)
            if m:
                out.append((m.group(2), m.group(1)))
    except Exception:
        pass
    return out


# ============================================================================= 统计
class ServerStats:
    def __init__(self):
        self.t0 = time.perf_counter()
        self.ts_bytes = 0
        self.udp_packets = 0
        self.lock = threading.Lock()

    def add(self, nbytes, packets=1):
        with self.lock:
            self.ts_bytes += nbytes
            self.udp_packets += packets

    def snapshot(self):
        el = time.perf_counter() - self.t0
        with self.lock:
            b, p = self.ts_bytes, self.udp_packets
        return {
            "seconds": el,
            "mbps": (b * 8 / el / 1e6) if el > 0 else 0.0,
            "mb": b / 1048576.0,
            "packets": p,
        }


# ============================================================================= 分发引擎
class StreamServer:
    """
    一路 ffmpeg 编码 → TS 管道 → 多 UDP 目标分发。
    """

    def __init__(self, cfg, on_log=None):
        self.cfg = cfg
        self.on_log = on_log or (lambda s: None)
        self.proc = None
        self.reader = None
        self.dispatcher = None
        self.stop_evt = threading.Event()
        self.stats = ServerStats()
        self.hls_proc = None
        self._last_err = ""
        self.targets = []  # [(ip, port, is_mcast)]

    def log(self, s):
        self.on_log(s)

    def _build_targets(self):
        cfg = self.cfg
        targets = []
        mode = cfg["mode"]
        if mode in ("multicast", "both"):
            targets.append((cfg["group"], int(cfg["port"]), True))
        if mode in ("unicast", "both"):
            for spec in cfg["unicast"].split(","):
                spec = spec.strip()
                if not spec:
                    continue
                if ":" in spec:
                    ip, pt = spec.rsplit(":", 1)
                    targets.append((ip, int(pt), False))
                else:
                    targets.append((spec, int(cfg["port"]) + 1, False))
        self.targets = targets
        return targets

    def _make_sockets(self):
        socks = []
        iface = self.cfg.get("iface") or auto_iface_ip()
        for ip, port, mcast in self.targets:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
            except Exception:
                pass
            if mcast:
                ttl = int(self.cfg.get("ttl", 1))
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, struct.pack("B", ttl & 0xFF))
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, struct.pack("B", 0))
                if iface and iface != "0.0.0.0":
                    try:
                        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(iface))
                    except Exception:
                        pass
            socks.append((s, (ip, port)))
        return socks

    def _ffmpeg_input(self):
        """返回 ffmpeg 输入参数列表。"""
        c = self.cfg
        src = c["source"]
        if src == "test":
            v = ("testsrc2=size=%dx%d:rate=%d" %
                 (int(c["width"]), int(c["height"]), int(c["fps"])))
            a = "sine=frequency=1000:sample_rate=48000"
            return ["-f", "lavfi", "-i", v, "-f", "lavfi", "-i", a]
        if src == "capture":
            args = []
            cam = c.get("camera", "").strip()
            mic = c.get("mic", "").strip()
            if cam and cam != "（无）":
                args += ["-f", "dshow", "-i", "video=" + cam]
                if mic and mic != "（无）":
                    args += ["-f", "dshow", "-i", "audio=" + mic]
                else:
                    # 只有视频，补静音音轨
                    args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono"]
            elif mic and mic != "（无）":
                # 只有音频，补测试彩条
                args += ["-f", "lavfi", "-i", "testsrc2=size=%dx%d:rate=%d" %
                         (int(c["width"]), int(c["height"]), int(c["fps"]))]
                args += ["-f", "dshow", "-i", "audio=" + mic]
            else:
                raise RuntimeError("本机采集需至少选择摄像头或麦克风")
            return args
        if src == "pull":
            return ["-i", c["url"].strip()]
        raise RuntimeError("未知输入源: " + str(src))

    def _build_cmd(self):
        c = self.cfg
        ff = c["ffmpeg"]
        cmd = [ff, "-hide_banner", "-loglevel", "warning", "-y"]
        if c.get("realtime", True) and c["source"] in ("test", "pull"):
            cmd += ["-re"]
        cmd += self._ffmpeg_input()
        # 视频编码
        cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                "-pix_fmt", "yuv420p",
                "-x264-params", "keyint=%d:repeat-headers=1" % max(10, int(c["fps"]) * 2),
                "-b:v", "%dk" % int(c["vbitrate"])]
        # 音频编码
        cmd += ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "1"]
        # 统一分辨率/帧率（对网络拉流可缩放；fps 用独立滤镜，scale 不带 fps 参数）
        cmd += ["-vf", "fps=%d,scale=%d:%d" % (int(c["fps"]), int(c["width"]), int(c["height"]))]
        # 时长限制
        if c.get("seconds", 0) and c["seconds"] > 0:
            cmd += ["-t", str(int(c["seconds"]))]
        # 输出 TS 到 stdout
        cmd += ["-map", "0:v:0", "-map", "1:a:0", "-f", "mpegts", "pipe:1"]
        return cmd

    def start(self):
        self.stop_evt.clear()
        self._build_targets()
        cmd = self._build_cmd()
        self.log("[命令] " + " ".join(cmd[:6]) + " ... (编码→TS管道)")
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0, creationflags=0x08000000)
        self._start_stderr_pump()
        self._start_dispatch()
        # 可选 HLS 输出（独立 ffmpeg 进程，同样输入）
        if self.cfg.get("hls"):
            self._start_hls()
        return True

    def _start_stderr_pump(self):
        def pump():
            p = self.proc
            if not p:
                return
            while True:
                line = p.stderr.readline()
                if not line:
                    break
                s = line.decode("utf-8", "replace").strip()
                if s:
                    self._last_err = s
                    if any(k in s.lower() for k in ("error", "invalid", "failed", "cannot")):
                        self.log("[ffmpeg] " + s)
        threading.Thread(target=pump, daemon=True).start()

    def _start_dispatch(self):
        socks = self._make_sockets()
        proc = self.proc

        def dispatch():
            # TS 包 188B；按 7 包 =1316B 聚合发包，符合常见 UDP TS 负载
            CHUNK = 188 * 7
            buf = bytearray()
            if socks:
                self.log("[分发] " + ", ".join(
                    ("组播" if mc else "单播") + " %s:%d" % (ip, pt)
                    for (s, (ip, pt)), mc in zip(socks, [t[2] for t in self.targets])))
            try:
                while not self.stop_evt.is_set():
                    data = proc.stdout.read(CHUNK - len(buf))
                    if not data:
                        break
                    buf.extend(data)
                    while len(buf) >= CHUNK:
                        pkt = bytes(buf[:CHUNK])
                        del buf[:CHUNK]
                        for s, addr in socks:
                            try:
                                s.sendto(pkt, addr)
                            except Exception:
                                pass
                        self.stats.add(len(pkt), len(socks))
                if buf:
                    for s, addr in socks:
                        try:
                            s.sendto(bytes(buf), addr)
                        except Exception:
                            pass
                    self.stats.add(len(buf), len(socks))
            except Exception as e:
                self.log("[分发错误] " + str(e))
            finally:
                for s, _ in socks:
                    try:
                        s.close()
                    except Exception:
                        pass
                self.log("[分发] 已停止")

        self.dispatcher = threading.Thread(target=dispatch, daemon=True)
        self.dispatcher.start()

    def _start_hls(self):
        c = self.cfg
        hls_dir = c.get("hls_dir") or os.path.join(
            os.environ.get("TEMP", "."), "aivox3_hls")
        os.makedirs(hls_dir, exist_ok=True)
        # 清理旧分片
        for f in os.listdir(hls_dir):
            if f.endswith((".ts", ".m3u8")):
                try:
                    os.remove(os.path.join(hls_dir, f))
                except Exception:
                    pass
        cmd = [c["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y"]
        if c.get("realtime", True) and c["source"] in ("test", "pull"):
            cmd += ["-re"]
        cmd += self._ffmpeg_input()
        cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-b:v", "%dk" % int(c["vbitrate"]), "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
                "-vf", "fps=%d,scale=%d:%d" % (int(c["fps"]), int(c["width"]), int(c["height"]))]
        if c.get("seconds", 0) and c["seconds"] > 0:
            cmd += ["-t", str(int(c["seconds"]))]
        cmd += ["-map", "0:v:0", "-map", "1:a:0",
                "-f", "hls", "-hls_time", "2", "-hls_list_size", "5",
                "-hls_flags", "delete_segments", os.path.join(hls_dir, "live.m3u8")]
        self.hls_proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, creationflags=0x08000000)
        port = int(c.get("hls_port", DEFAULT_HLS_PORT))
        self._start_http_server(hls_dir, port)
        self.cfg["hls_url"] = "http://<本机IP>:%d/live.m3u8" % port
        self.log("[HLS] " + self.cfg["hls_url"] + "  (目录 " + hls_dir + ")")

    def _start_http_server(self, directory, port):
        import functools
        import http.server
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=directory)
        try:
            httpd = http.server.ThreadingHTTPServer(("0.0.0.0", port), handler)
        except Exception as e:
            self.log("[HLS HTTP] 端口占用 " + str(e))
            return
        def serve():
            try:
                httpd.serve_forever()
            except Exception:
                pass
        self.httpd = httpd
        threading.Thread(target=serve, daemon=True).start()

    def stop(self):
        self.stop_evt.set()
        for p in (self.proc, self.hls_proc):
            if p and p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=3)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass
        if getattr(self, "httpd", None):
            try:
                self.httpd.shutdown()
            except Exception:
                pass
        self.log("[系统] 已停止")

    def wait(self, timeout=None):
        if self.proc:
            try:
                return self.proc.wait(timeout=timeout)
            except Exception:
                return None
        return None

    def is_running(self):
        return self.proc is not None and self.proc.poll() is None


# ============================================================================= CLI
def run_cli(args):
    ff = find_ffmpeg()
    if not ff:
        print("[错误] 未找到 ffmpeg。请安装后重试，或把它放到本程序同目录。")
        return 2
    if args.list_devices:
        print("ffmpeg:", ff)
        for kind, name in dshow_devices(ff):
            print("  [%s] %s" % (kind, name))
        return 0
    cfg = dict(
        ffmpeg=ff, source=args.source, mode=args.mode, group=args.group, port=args.port,
        unicast=args.unicast, iface=args.iface or auto_iface_ip(), ttl=args.ttl,
        camera=args.camera, mic=args.mic, url=args.url, width=args.width, height=args.height,
        fps=args.fps, vbitrate=args.vbitrate, seconds=args.seconds, hls=args.hls,
        hls_port=args.hls_port, realtime=True,
    )
    print("[配置] 源=%s 模式=%s 分辨率=%dx%d@%d 视频码率=%dk" %
          (cfg["source"], cfg["mode"], cfg["width"], cfg["height"], cfg["fps"], cfg["vbitrate"]))
    srv = StreamServer(cfg, on_log=lambda m: print(m))
    srv.start()
    try:
        while srv.is_running() and not (args.seconds > 0 and time.perf_counter() - srv.stats.t0 > args.seconds + 3):
            time.sleep(0.5)
            st = srv.stats.snapshot()
            print("\r[状态] %.0fs  %.2f Mbps  %.1f MB  %d 包" %
                  (st["seconds"], st["mbps"], st["mb"], st["packets"]), end="", flush=True)
    except KeyboardInterrupt:
        print("\n[中断] 停止中...")
    finally:
        srv.stop()
    print("\n完成。")
    return 0


# ============================================================================= GUI
def run_gui():
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog
    ff = find_ffmpeg()
    root = tk.Tk()
    header, content = ui_theme.setup(root, APP_TITLE,
                                     "SRS 架构 · 一次编码多路分发 · 组播/单播/HLS",
                                     "760x720", (700, 640))
    if not ff:
        messagebox.showwarning(APP_TITLE, "未找到 ffmpeg，部分功能不可用。请安装 ffmpeg 或放到程序同目录。")

    # ---- 输入源 ----
    f0 = ui_theme.card(content, "① 输入源（Ingest）")
    f0.pack(fill="x", pady=(0, 8))
    v_src = tk.StringVar(value="test")
    for i, (val, txt) in enumerate([("test", "内置测试流(1k音+彩条)"), ("capture", "本机摄像头+麦克风"), ("pull", "网络拉流(URL)")]):
        ttk.Radiobutton(f0, text=txt, variable=v_src, value=val).grid(row=0, column=i, sticky="w", padx=(6, 18), pady=6)

    cam_list = []
    mic_list = []
    if ff:
        for kind, name in dshow_devices(ff):
            (cam_list if kind == "video" else mic_list).append(name)
    v_cam = tk.StringVar(value=cam_list[0] if cam_list else "（无）")
    v_mic = tk.StringVar(value="（无）")
    v_url = tk.StringVar(value="rtmp://127.0.0.1/live/stream")

    row1 = tk.Frame(f0, bg=ui_theme.BG_CARD)
    row1.grid(row=1, column=0, columnspan=3, sticky="ew", padx=4, pady=(2, 6))
    tk.Label(row1, text="摄像头", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(6, 3))
    cb_cam = ttk.Combobox(row1, textvariable=v_cam, values=["（无）"] + cam_list, width=26, state="readonly")
    cb_cam.pack(side="left", padx=3)
    tk.Label(row1, text="麦克风", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(12, 3))
    cb_mic = ttk.Combobox(row1, textvariable=v_mic, values=["（无）"] + mic_list, width=24, state="readonly")
    cb_mic.pack(side="left", padx=3)
    row2 = tk.Frame(f0, bg=ui_theme.BG_CARD)
    row2.grid(row=2, column=0, columnspan=3, sticky="ew", padx=4, pady=(0, 6))
    tk.Label(row2, text="拉流URL", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(6, 3))
    ttk.Entry(row2, textvariable=v_url, width=62).pack(side="left", padx=3, fill="x", expand=True)

    # ---- 输出模式 ----
    f1 = ui_theme.card(content, "② 发射模式（Delivery）—— 一次编码，多路分发")
    f1.pack(fill="x", pady=(0, 8))
    v_mode = tk.StringVar(value="both")
    for i, (val, txt) in enumerate([("multicast", "仅组播"), ("unicast", "仅单播"), ("both", "组播+单播同时")]):
        ttk.Radiobutton(f1, text=txt, variable=v_mode, value=val).grid(row=0, column=i, sticky="w", padx=(6, 20), pady=5)
    g1 = tk.Frame(f1, bg=ui_theme.BG_CARD); g1.grid(row=1, column=0, columnspan=3, sticky="ew", padx=4, pady=(2, 4))
    v_group = tk.StringVar(value=DEFAULT_GROUP)
    v_port = tk.StringVar(value=str(DEFAULT_PORT))
    v_uni = tk.StringVar(value=DEFAULT_UNICAST)
    v_iface = tk.StringVar(value=auto_iface_ip())
    for lab, var, w in [("组播地址", v_group, 17), ("端口", v_port, 7),
                        ("单播目标(多个用逗号)", v_uni, 26), ("本机网卡IP", v_iface, 15)]:
        tk.Label(g1, text=lab, bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(6, 3))
        ttk.Entry(g1, textvariable=var, width=w).pack(side="left", padx=3)
    g2 = tk.Frame(f1, bg=ui_theme.BG_CARD); g2.grid(row=2, column=0, columnspan=3, sticky="ew", padx=4, pady=(0, 4))
    v_w = tk.StringVar(value="640"); v_h = tk.StringVar(value="480"); v_fps = tk.StringVar(value="25"); v_br = tk.StringVar(value="1200")
    for lab, var, w in [("宽", v_w, 6), ("高", v_h, 6), ("帧率", v_fps, 6), ("视频码率kbps", v_br, 8)]:
        tk.Label(g2, text=lab, bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(6, 3))
        ttk.Entry(g2, textvariable=var, width=w).pack(side="left", padx=3)
    g3 = tk.Frame(f1, bg=ui_theme.BG_CARD); g3.grid(row=3, column=0, columnspan=3, sticky="ew", padx=4, pady=(0, 4))
    v_hls = tk.BooleanVar(value=True)
    v_hls_port = tk.StringVar(value=str(DEFAULT_HLS_PORT))
    ttk.Checkbutton(g3, text="同时开启 HLS 拉流", variable=v_hls).pack(side="left", padx=(6, 6))
    tk.Label(g3, text="HTTP端口", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(6, 3))
    ttk.Entry(g3, textvariable=v_hls_port, width=7).pack(side="left", padx=3)
    tk.Label(g3, text="（浏览器/VLC 打开 http://本机IP:端口/live.m3u8）",
             bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.MONO_SM).pack(side="left", padx=8)

    # ---- 控制区 ----
    f2 = tk.Frame(content, bg=ui_theme.BG)
    f2.pack(fill="x", pady=(2, 6))
    btn_start = ttk.Button(f2, text="▶ 开始推流", style="Accent.TButton")
    btn_start.pack(side="left", padx=(4, 6))
    btn_stop = ttk.Button(f2, text="■ 停止", state="disabled")
    btn_stop.pack(side="left", padx=4)
    v_seconds = tk.StringVar(value="0")
    tk.Label(f2, text="时长(秒,0=持续)", bg=ui_theme.BG, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(16, 3))
    ttk.Entry(f2, textvariable=v_seconds, width=7).pack(side="left", padx=3)
    lbl_hint = tk.Label(f2, text="就绪", bg=ui_theme.BG, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT)
    lbl_hint.pack(side="left", padx=12)

    # ---- 日志/统计 ----
    f3 = ui_theme.card(content, "运行日志 / 实时状态")
    f3.pack(fill="both", expand=True)
    txt_log = ui_theme.stat_text(f3, height=12)
    txt_log.pack(fill="both", expand=True, padx=2, pady=2)

    srv = [None]

    def log(msg):
        try:
            txt_log.insert("end", msg + "\n")
            txt_log.see("end")
        except Exception:
            pass

    def on_start():
        if not ff:
            messagebox.showerror(APP_TITLE, "未找到 ffmpeg")
            return
        cfg = dict(
            ffmpeg=ff, source=v_src.get(), mode=v_mode.get(), group=v_group.get().strip(),
            port=int(v_port.get() or DEFAULT_PORT), unicast=v_uni.get().strip(),
            iface=v_iface.get().strip() or auto_iface_ip(), ttl=1,
            camera=v_cam.get(), mic=v_mic.get(), url=v_url.get().strip(),
            width=int(v_w.get() or 640), height=int(v_h.get() or 480),
            fps=int(v_fps.get() or 25), vbitrate=int(v_br.get() or 1200),
            seconds=int(v_seconds.get() or 0), hls=v_hls.get(),
            hls_port=int(v_hls_port.get() or DEFAULT_HLS_PORT), realtime=True,
        )
        s = StreamServer(cfg, on_log=log)
        try:
            s.start()
        except Exception as e:
            messagebox.showerror(APP_TITLE, "启动失败: " + str(e))
            return
        srv[0] = s
        ui_theme.set_lamp(header, ui_theme.GREEN)
        btn_start.config(state="disabled")
        btn_stop.config(state="normal")
        lbl_hint.config(text="运行中…", fg=ui_theme.GREEN)
        log("[系统] 服务端已启动")

    def on_stop():
        if srv[0]:
            srv[0].stop()
            srv[0] = None
        ui_theme.set_lamp(header, ui_theme.FG_MUTED)
        btn_start.config(state="normal")
        btn_stop.config(state="disabled")
        lbl_hint.config(text="已停止", fg=ui_theme.FG_MUTED)

    btn_start.config(command=on_start)
    btn_stop.config(command=on_stop)

    def tick():
        s = srv[0]
        if s and s.is_running():
            st = s.stats.snapshot()
            lbl_hint.config(text="运行 %.0fs · %.2f Mbps · %d 包" %
                            (st["seconds"], st["mbps"], st["packets"]))
            root.after(500, tick)
        elif s and s.proc and s.proc.poll() is not None:
            # 自然结束（时长限制）
            rc = s.proc.poll()
            log("[系统] 编码进程结束 (rc=%s)" % rc)
            srv[0] = None
            ui_theme.set_lamp(header, ui_theme.FG_MUTED)
            btn_start.config(state="normal")
            btn_stop.config(state="disabled")
            lbl_hint.config(text="已结束", fg=ui_theme.FG_MUTED)
            root.after(500, tick)
        else:
            root.after(500, tick)
    root.after(500, tick)

    def sync_source():
        src = v_src.get()
        cb_cam.config(state="readonly" if src == "capture" else "disabled")
        cb_mic.config(state="readonly" if src == "capture" else "disabled")
        for w in row2.winfo_children():
            try:
                w.config(state="normal" if src == "pull" else "disabled")
            except Exception:
                pass
    v_src.trace_add("write", lambda *_: sync_source())
    sync_source()

    root.protocol("WM_DELETE_WINDOW", lambda: (on_stop() if srv[0] else None, root.destroy()))
    root.mainloop()


def build_parser():
    ap = argparse.ArgumentParser(description="AI-VOX3 音视频流媒体服务端 v3（SRS 架构）")
    ap.add_argument("--source", choices=["test", "capture", "pull"], default="test")
    ap.add_argument("--mode", choices=["multicast", "unicast", "both"], default="both")
    ap.add_argument("--group", default=DEFAULT_GROUP)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--unicast", default=DEFAULT_UNICAST, help="单播目标 IP:端口，多个逗号分隔")
    ap.add_argument("--iface", default="", help="组播出口网卡 IP")
    ap.add_argument("--ttl", type=int, default=1)
    ap.add_argument("--camera", default="")
    ap.add_argument("--mic", default="")
    ap.add_argument("--url", default="")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--fps", type=int, default=25)
    ap.add_argument("--vbitrate", type=int, default=1200)
    ap.add_argument("--seconds", type=int, default=0)
    ap.add_argument("--hls", action="store_true", help="同时开启 HLS 拉流")
    ap.add_argument("--hls-port", type=int, default=DEFAULT_HLS_PORT)
    ap.add_argument("--list-devices", action="store_true")
    ap.add_argument("--nogui", action="store_true")
    return ap


def main():
    args = build_parser().parse_args()
    if args.nogui or args.list_devices or args.seconds > 0 or args.source != "test":
        return run_cli(args)
    run_gui()
    return 0


if __name__ == "__main__":
    sys.exit(main())
