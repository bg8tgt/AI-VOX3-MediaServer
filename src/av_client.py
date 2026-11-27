#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
av_client.py —— AI-VOX3 音视频接收端 v4（v7.6 同步版）

与 v7.6 MediaServer 配套：
  · 局域网自动发现：组播通告 + 广播/单播 probe + HTTP 兜底，三条链路互为备份；
    发现到的服务器/通道点一下就把组播地址、端口、单播地址、HTTP 拉流地址全部自动填入。
  · 组播 / 单播 / 两者同时 / HTTP 拉流 四种接收模式。
  · 低资源播放：低延迟参数、批量写、限长队列、低优先级进程、stderr 不阻塞、
    可选静音与窗口缩放、无播放时不启解码器、统计刷新降频。
  · UI 美化：中文分区卡片、发现列表、状态灯、总览统计（顶部功能区 + 底部状态条）。
  · 自动缩放：随窗口尺寸自适应，顶部与底部均可切换固定档位。

用法：
  python av_client.py                         # 图形界面（默认）
  python av_client.py --discover 6            # 仅扫描局域网 6 秒并打印
  python av_client.py --nogui --mode unicast --port 6001 --seconds 8
  python av_client.py --nogui --mode http --http-url http://127.0.0.1:8090/live/ch1.ts --seconds 8
"""
import argparse
import os
import queue
import socket
import struct
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_theme as th
import lan_discovery as LD
from av_server import find_ffmpeg, find_ffplay, auto_iface_ip

APP_TITLE = "AI-VOX3 音视频接收端 v4"
DEFAULT_GROUP = "239.255.43.100"
DEFAULT_PORT = 6000

# Windows 进程标志：不弹控制台 + 低于正常优先级（降低播放对整机的影响）
CREATE_NO_WINDOW = 0x08000000
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
LOW_PRIORITY_FLAGS = CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS

# 画质 / 资源档位：窗口越小、音频解码越少，CPU/GPU 占用越低
QUALITY_PRESETS = {
    "极省资源": {"w": 640, "h": 360, "an": True, "threads": 1},
    "均衡（推荐）": {"w": 960, "h": 540, "an": False, "threads": 2},
    "原画（高画质）": {"w": 0, "h": 0, "an": False, "threads": 0},
}
DEFAULT_QUALITY = "均衡（推荐）"


# ============================================================================= 统计
class RxStats:
    def __init__(self):
        self.t0 = time.perf_counter()
        self.packets = 0
        self.bytes = 0
        self.dropped = 0
        self.peak = 0.0
        self.lock = threading.Lock()

    def add(self, n, dropped=0):
        with self.lock:
            self.packets += 1
            self.bytes += n
            self.dropped += dropped
            el = time.perf_counter() - self.t0
            if el > 0.5:
                cur = self.bytes * 8 / el / 1e6
                if cur > self.peak:
                    self.peak = cur

    def snapshot(self):
        el = time.perf_counter() - self.t0
        with self.lock:
            p, b, d, pk = self.packets, self.bytes, self.dropped, self.peak
        return {"seconds": el, "packets": p, "dropped": d,
                "mbps": (b * 8 / el / 1e6) if el > 0 else 0.0,
                "peak": pk, "mb": b / 1048576.0}


# ============================================================================= 播放器
def ffplay_base_args(noaudio=False, quality=DEFAULT_QUALITY, title=""):
    """低延迟、低资源 ffplay 参数（播放与资源优化的唯一来源，便于回归测试断言）。"""
    p = QUALITY_PRESETS.get(quality, QUALITY_PRESETS[DEFAULT_QUALITY])
    cmd = ["-hide_banner", "-loglevel", "error", "-nostats",
           "-fflags", "+nobuffer+fastseek+flush_packets",
           "-flags", "low_delay", "-framedrop", "-autoexit",
           "-analyzeduration", "0", "-probesize", "32768", "-sync", "ext"]
    if p["threads"]:
        cmd += ["-threads", str(p["threads"])]
    if noaudio or p["an"]:
        cmd += ["-an"]
    if title:
        cmd += ["-window_title", title]
    if p["w"] and p["h"]:
        cmd += ["-x", str(p["w"]), "-y", str(p["h"])]
    return cmd


def _spawn_ffplay(cmd):
    return subprocess.Popen(cmd, stdin=subprocess.PIPE if "pipe:0" in cmd else None,
                            stdout=subprocess.DEVNULL,
                            # 关键：旧版用 stderr=PIPE 却无人读取，日志写满管道会卡死播放器
                            stderr=subprocess.DEVNULL,
                            creationflags=LOW_PRIORITY_FLAGS)


# ============================================================================= 单路接收器
class StreamReceiver:
    """接收一路 TS over UDP，批量分发给 ffplay 播放与录制文件。"""

    def __init__(self, cfg, label, on_log=None):
        self.cfg = cfg
        self.label = label
        self.on_log = on_log or (lambda s: None)
        self.stop_evt = threading.Event()
        self.stats = RxStats()
        self.sock = None
        self.ffplay = None
        # 限长队列：低配 PC 也不会因播放卡顿无限吃内存
        self.q = queue.Queue(maxsize=256)
        self.rec_file = None
        self.quality = cfg.get("quality", DEFAULT_QUALITY)

    def log(self, s):
        self.on_log("[" + self.label + "] " + s)

    def _open_socket(self):
        c = self.cfg
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2 << 20)
        except Exception:
            pass
        if c.get("is_mcast"):
            s.bind(("", int(c["port"])))
            mreq = struct.pack("4s4s", socket.inet_aton(c["group"]),
                               socket.inet_aton(c.get("iface") or "0.0.0.0"))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        else:
            s.bind((c.get("bind_ip") or "0.0.0.0", int(c["port"])))
        s.settimeout(0.5)
        return s

    def start(self):
        c = self.cfg
        self.sock = self._open_socket()
        if c.get("play") and c.get("ffplay"):
            cmd = [c["ffplay"]] + ffplay_base_args(
                noaudio=c.get("noaudio", False), quality=self.quality,
                title=c.get("title") or APP_TITLE) + ["-f", "mpegts", "-i", "pipe:0"]
            try:
                self.ffplay = _spawn_ffplay(cmd)
                self.log("播放器已启动（%s / 低优先级 / 批量写）" % self.quality)
            except Exception as e:
                self.log("播放器启动失败（仍可录制）: %s" % e)
                self.ffplay = None
        if c.get("record"):
            path = c["record"]
            if c.get("is_mcast") and c.get("mode") == "both":
                base, ext = os.path.splitext(path)
                path = base + "_mcast" + ext
            self.rec_file = open(path, "wb")
            self.log("录制 → " + path)
        threading.Thread(target=self._reader, daemon=True, name="rx-read-" + self.label).start()
        threading.Thread(target=self._writer, daemon=True, name="rx-write-" + self.label).start()
        return True

    def _reader(self):
        while not self.stop_evt.is_set():
            try:
                data, _ = self.sock.recvfrom(65535)
                if not data:
                    continue
                # 丢弃尾部不足 188 字节的零头（旧实现切掉了整包开头，会让播放器丢关键帧）
                rem = len(data) % 188
                if rem:
                    data = data[:len(data) - rem]
                if not data:
                    continue
                dropped = 0
                try:
                    self.q.put_nowait(data)
                except queue.Full:
                    try:
                        self.q.get_nowait()      # 丢最旧，保证低延迟
                    except queue.Empty:
                        pass
                    self.q.put_nowait(data)
                    dropped = 1
                self.stats.add(len(data), dropped)
            except socket.timeout:
                continue
            except OSError:
                break

    def _writer(self):
        """批量合并写：一次 syscall 写 256KB，显著降低 CPU 占用。"""
        while not self.stop_evt.is_set() or not self.q.empty():
            try:
                first = self.q.get(timeout=0.2)
            except queue.Empty:
                continue
            chunks, total = [first], len(first)
            while total < (256 << 10):
                try:
                    d = self.q.get_nowait()
                except queue.Empty:
                    break
                chunks.append(d)
                total += len(d)
            buf = b"".join(chunks) if len(chunks) > 1 else first
            if self.rec_file:
                try:
                    self.rec_file.write(buf)
                except Exception:
                    pass
            if self.ffplay and self.ffplay.stdin:
                try:
                    self.ffplay.stdin.write(buf)
                except Exception:
                    pass

    def stop(self):
        self.stop_evt.set()
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
        if self.ffplay:
            try:
                if self.ffplay.stdin:
                    self.ffplay.stdin.close()
                self.ffplay.wait(timeout=3)
            except Exception:
                try:
                    self.ffplay.kill()
                except Exception:
                    pass
        if self.rec_file:
            try:
                self.rec_file.flush()
                self.rec_file.close()
            except Exception:
                pass
        self.log("已停止")


class HttpReceiver:
    """HTTP-TS 直拉：ffplay 自己拉流，Python 完全不搬运数据（最省 PC 资源的模式）。"""

    def __init__(self, cfg, label, on_log=None):
        self.cfg = cfg
        self.label = label
        self.on_log = on_log or (lambda s: None)
        self.ffplay = None
        self.stats = RxStats()

    def log(self, s):
        self.on_log("[" + self.label + "] " + s)

    def start(self):
        c = self.cfg
        if not (c.get("play") and c.get("ffplay") and c.get("http_url")):
            raise RuntimeError("HTTP 模式需要 ffplay 与 HTTP 拉流地址")
        cmd = [c["ffplay"]] + ffplay_base_args(
            noaudio=c.get("noaudio", False), quality=c.get("quality", DEFAULT_QUALITY),
            title=c.get("title") or APP_TITLE) + ["-i", c["http_url"]]
        self.ffplay = _spawn_ffplay(cmd)
        self.log("HTTP 直拉播放（零转搬 / 低优先级）：" + c["http_url"])
        return True

    def stop(self):
        if self.ffplay:
            try:
                self.ffplay.terminate()
                self.ffplay.wait(timeout=3)
            except Exception:
                try:
                    self.ffplay.kill()
                except Exception:
                    pass
        self.log("已停止")


# ============================================================================= 多路管理
class ReceiverManager:
    def __init__(self, cfg, on_log=None):
        self.cfg = cfg
        self.on_log = on_log or (lambda s: None)
        self.receivers = []

    def start(self):
        c = self.cfg
        ffplay = find_ffplay(c.get("ffmpeg"))
        base = dict(c)
        base["ffplay"] = ffplay
        base["play"] = c.get("play", True) and bool(ffplay)
        mode = c.get("mode", "both")
        if mode == "http":
            if not base["play"]:
                raise RuntimeError("未找到 ffplay，无法使用 HTTP 拉流模式")
            r = HttpReceiver(dict(base, title=APP_TITLE + " - HTTP"), "HTTP", self.on_log)
            r.start()
            self.receivers.append(r)
        else:
            if mode in ("multicast", "both"):
                r = StreamReceiver(dict(base, is_mcast=True, port=c["port"],
                                        title=APP_TITLE + " - 组播"), "组播", self.on_log)
                r.start()
                self.receivers.append(r)
            if mode in ("unicast", "both"):
                up = c.get("unicast", "0.0.0.0:6001")
                if ":" in up:
                    ip, pt = up.rsplit(":", 1)
                else:
                    ip, pt = "0.0.0.0", up
                r = StreamReceiver(dict(base, is_mcast=False, bind_ip=ip, port=int(pt),
                                        title=APP_TITLE + " - 单播"), "单播", self.on_log)
                r.start()
                self.receivers.append(r)
        if not self.receivers:
            raise RuntimeError("没有可启动的接收通道")
        return True

    def stats(self):
        return {r.label: r.stats.snapshot() for r in self.receivers}

    def stop(self):
        for r in self.receivers:
            r.stop()
        self.receivers = []


# ============================================================================= CLI
def run_discover_cli(seconds):
    cli = LD.DiscoveryClient(on_log=lambda s: print(s))
    if not cli.start():
        print("[错误] 无法绑定发现端口 %d" % LD.DISCOVERY_PORT)
        return 2
    print("[发现] 扫描中（组播 %s:%d + 广播单播探测）…" %
          (LD.DISCOVERY_GROUP, LD.DISCOVERY_PORT))
    t0 = time.time()
    try:
        while time.time() - t0 < seconds:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    rows = cli.all_channels()
    servers = cli.snapshot(include_stale=True)
    for s in servers:
        print("服务器 %s  %s:%s  通道 %s  方式=%s" %
              (s.get("name"), s.get("ip"), s.get("http_port"),
               s.get("channel_count"), s.get("via")))
        for c in s.get("channels", []):
            print("   %-16s udp://@%s:%s  单播=%s  %s" %
                  (c.get("key"), c.get("group"), c.get("port"),
                   c.get("unicast"), c.get("http_ts")))
    cli.stop()
    print("共发现 %d 台服务器 / %d 个通道。" % (len(servers), len(rows)))
    return 0


def run_cli(args):
    ff = find_ffmpeg()
    if args.list_ffmpeg:
        print("ffmpeg:", ff)
        print("ffplay:", find_ffplay(ff) or "未找到")
        return 0
    if not ff and args.mode != "http":
        print("[错误] 未找到 ffmpeg/ffplay")
        return 2
    cfg = dict(ffmpeg=ff, mode=args.mode, group=args.group, port=args.port,
               unicast=args.unicast, iface=args.iface, play=not args.noplay,
               record=args.record, seconds=args.seconds,
               http_url=args.http_url, quality=args.quality,
               noaudio=args.noaudio, low_cpu=not args.no_lowcpu)
    mgr = ReceiverManager(cfg, on_log=lambda m: print(m))
    try:
        mgr.start()
    except Exception as e:
        print("[错误] 启动失败:", e)
        return 3
    print("[接收] 模式=%s 画质=%s 播放=%s 录制=%s" %
          (cfg["mode"], cfg["quality"], cfg["play"], cfg["record"] or "无"))
    try:
        t0 = time.perf_counter()
        while True:
            time.sleep(1.0)          # 统计刷新降频：0.5s → 1s
            st = mgr.stats()
            parts = ["%s %.0fs %.2fMbps %d包" % (k, s["seconds"], s["mbps"], s["packets"])
                     for k, s in st.items()]
            print("\r[状态] " + (" | ".join(parts) if parts else "HTTP 直拉播放中"),
                  end="", flush=True)
            if args.seconds > 0 and time.perf_counter() - t0 > args.seconds:
                break
    except KeyboardInterrupt:
        print("\n[中断]")
    finally:
        mgr.stop()
    print("\n完成。")
    return 0


# ============================================================================= GUI
def run_gui():
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog
    ff = find_ffmpeg()
    ffplay = find_ffplay(ff)
    root = tk.Tk()
    header, content = th.setup(
        root, APP_TITLE,
        "局域网自动发现 · 地址自动填入 · 低资源播放 · 组播/单播/HTTP",
        "1180x860", (920, 660))
    if not ffplay:
        messagebox.showwarning(APP_TITLE, "未找到 ffplay，播放不可用（仍可录制 / 发现设备）。")

    # ---------------- 顶部功能区：缩放 + 总览入口 ----------------
    v_zoom = tk.StringVar(value="自动")
    v_zoom2 = tk.StringVar(value="自动")
    ZOOMS = ("自动", "80%", "100%", "125%", "150%")
    lbl_zoom = lbl_zoom2 = kpi_zoom = None

    def sync_zoom_labels(f):
        txt = "%d%%" % round(f * 100)
        if lbl_zoom is not None:
            try:
                lbl_zoom.config(text="缩放：" + txt)
            except Exception:
                pass
        if lbl_zoom2 is not None:
            try:
                lbl_zoom2.config(text="自动缩放 " + txt)
            except Exception:
                pass
        if kpi_zoom is not None:
            try:
                kpi_zoom.config(text=txt)
            except Exception:
                pass

    scaler = th.AutoScaler(root, base=(1180, 860), low=0.75, high=1.5,
                           on_change=sync_zoom_labels)

    def on_zoom(_=None, src=None):
        val = (src or v_zoom).get()
        scaler.set_mode(val)
        for var in (v_zoom, v_zoom2):
            if var.get() != val:
                var.set(val)
        sync_zoom_labels(scaler.factor)

    tk.Label(header, text="自动缩放", bg=th.BG, fg=th.FG_MUTED,
             font=th.UI_FONT).pack(side="right", padx=(4, 3))
    cb_zoom = ttk.Combobox(header, textvariable=v_zoom, values=ZOOMS,
                           width=8, state="readonly")
    cb_zoom.pack(side="right", padx=2)
    cb_zoom.bind("<<ComboboxSelected>>", lambda e: on_zoom(src=v_zoom))
    lbl_zoom = tk.Label(header, text="缩放：100%", bg=th.BG, fg=th.CYAN,
                        font=th.UI_FONT)
    lbl_zoom.pack(side="right", padx=(2, 8))
    # 顶部功能区同样一步直达总览大屏（与控制条、底部状态条三处一致）
    btn_ov_top = ttk.Button(header, text="▣ 总览大屏", width=12)
    btn_ov_top.pack(side="right", padx=(4, 8))

    # ---------------- ① 局域网发现 ----------------
    disc_card = th.card(content, "① 局域网发现 · 服务器与通道（单击某行即自动填入地址）")
    disc_card.pack(fill="x", pady=(0, 8))
    bar = tk.Frame(disc_card, bg=th.BG_CARD)
    bar.pack(fill="x", padx=2, pady=(2, 6))
    btn_probe = ttk.Button(bar, text="⟳ 立即重新探测", width=16)
    btn_probe.pack(side="left", padx=(4, 8))
    tk.Label(bar, text="单播探测 IP", bg=th.BG_CARD, fg=th.FG_MUTED,
             font=th.UI_FONT).pack(side="left")
    v_probe_ip = tk.StringVar(value="")
    ttk.Entry(bar, textvariable=v_probe_ip, width=16).pack(side="left", padx=3)
    v_probe_port = tk.StringVar(value="8090")
    ttk.Entry(bar, textvariable=v_probe_port, width=7).pack(side="left", padx=3)
    btn_uni = ttk.Button(bar, text="单播 / HTTP 探测", width=16)
    btn_uni.pack(side="left", padx=6)
    btn_fill = ttk.Button(bar, text="★ 一键填入选中通道", style="Accent.TButton", width=20)
    btn_fill.pack(side="left", padx=6)
    lbl_disc = tk.Label(bar, text="正在扫描局域网…", bg=th.BG_CARD, fg=th.CYAN,
                        font=th.UI_FONT_B)
    lbl_disc.pack(side="right", padx=8)

    tv_frame = tk.Frame(disc_card, bg=th.BG_CARD)
    tv_frame.pack(fill="both", expand=True, padx=2, pady=(0, 4))
    cols = ("name", "addr", "key", "mcast", "unicast", "via", "age")
    tv = ttk.Treeview(tv_frame, columns=cols, show="headings", height=4)
    heads = [("name", "服务器", 150), ("addr", "IP : HTTP", 130), ("key", "通道", 110),
             ("mcast", "组播地址", 165), ("unicast", "单播地址", 150),
             ("via", "发现方式", 100), ("age", "可见", 65)]
    for k, t, w in heads:
        tv.heading(k, text=t)
        tv.column(k, width=w, anchor="w")
    sb = ttk.Scrollbar(tv_frame, orient="vertical", command=tv.yview)
    tv.configure(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y")
    tv.pack(side="left", fill="both", expand=True)
    row_map = {}

    # ---------------- ② 接收参数 ----------------
    cfg_card = th.card(content, "② 接收参数（发现后自动填入，也可手工修改）")
    cfg_card.pack(fill="x", pady=(0, 8))
    v_mode = tk.StringVar(value="both")
    v_group = tk.StringVar(value=DEFAULT_GROUP)
    v_port = tk.StringVar(value=str(DEFAULT_PORT))
    v_uni = tk.StringVar(value="0.0.0.0:6001")
    v_iface = tk.StringVar(value=auto_iface_ip())
    v_httpurl = tk.StringVar(value="")
    v_server_ip = tk.StringVar(value="")
    v_server_port = tk.StringVar(value="8090")

    r1 = tk.Frame(cfg_card, bg=th.BG_CARD); r1.pack(fill="x", padx=4, pady=3)
    tk.Label(r1, text="接收模式", bg=th.BG_CARD, fg=th.FG_MUTED,
             font=th.UI_FONT).pack(side="left", padx=(4, 8))
    for val, txt in [("multicast", "组播"), ("unicast", "单播"),
                     ("both", "组播+单播"), ("http", "HTTP 直拉（最省资源）")]:
        ttk.Radiobutton(r1, text=txt, variable=v_mode, value=val).pack(side="left", padx=(4, 12))

    def field(parent, label, var, width):
        tk.Label(parent, text=label, bg=th.BG_CARD, fg=th.FG_MUTED,
                 font=th.UI_FONT).pack(side="left", padx=(6, 3))
        ttk.Entry(parent, textvariable=var, width=width).pack(side="left", padx=3)

    r2 = tk.Frame(cfg_card, bg=th.BG_CARD); r2.pack(fill="x", padx=4, pady=3)
    field(r2, "组播地址", v_group, 18)
    field(r2, "组播端口", v_port, 8)
    field(r2, "单播绑定", v_uni, 20)
    field(r2, "本机网卡", v_iface, 16)
    r3 = tk.Frame(cfg_card, bg=th.BG_CARD); r3.pack(fill="x", padx=4, pady=3)
    field(r3, "HTTP 地址", v_httpurl, 55)
    field(r3, "服务器IP", v_server_ip, 16)
    field(r3, "端口", v_server_port, 7)

    # ---------------- ③ 播放与资源 ----------------
    pl_card = th.card(content, "③ 播放器 / PC 资源优化")
    pl_card.pack(fill="x", pady=(0, 8))
    v_play = tk.BooleanVar(value=bool(ffplay))
    v_rec = tk.BooleanVar(value=False)
    v_noaudio = tk.BooleanVar(value=False)
    v_lowcpu = tk.BooleanVar(value=True)
    v_quality = tk.StringVar(value=DEFAULT_QUALITY)
    v_recpath = tk.StringVar(value=os.path.join(
        os.environ.get("USERPROFILE", "."), "Desktop", "aivox3_record.ts"))
    p1 = tk.Frame(pl_card, bg=th.BG_CARD); p1.pack(fill="x", padx=4, pady=3)
    ttk.Checkbutton(p1, text="播放（ffplay）", variable=v_play).pack(side="left", padx=(4, 10))
    ttk.Checkbutton(p1, text="低资源模式（低延迟 + 低优先级）", variable=v_lowcpu).pack(side="left", padx=6)
    ttk.Checkbutton(p1, text="静音（省音频解码）", variable=v_noaudio).pack(side="left", padx=6)
    tk.Label(p1, text="画质档位", bg=th.BG_CARD, fg=th.FG_MUTED,
             font=th.UI_FONT).pack(side="left", padx=(14, 3))
    cb_q = ttk.Combobox(p1, textvariable=v_quality, values=tuple(QUALITY_PRESETS),
                        width=16, state="readonly")
    cb_q.pack(side="left", padx=3)
    p2 = tk.Frame(pl_card, bg=th.BG_CARD); p2.pack(fill="x", padx=4, pady=3)
    ttk.Checkbutton(p2, text="录制到 TS 文件（无损）", variable=v_rec).pack(side="left", padx=(4, 8))
    ttk.Entry(p2, textvariable=v_recpath, width=52).pack(side="left", padx=3)
    ttk.Button(p2, text="浏览…", width=8, command=lambda: v_recpath.set(
        filedialog.asksaveasfilename(defaultextension=".ts",
                                     initialfile="aivox3_record.ts") or v_recpath.get()
    )).pack(side="left", padx=3)

    # ---------------- ④ 总览统计（顶部功能区可见） ----------------
    ov_card = th.card(content, "④ 接收总览 · Dashboard（顶部功能区 / 底部状态条同步显示）")
    ov_card.pack(fill="x", pady=(0, 8))
    kpi_frame = tk.Frame(ov_card, bg=th.BG_CARD)
    kpi_frame.pack(fill="x", padx=6, pady=4)
    kpis = {}
    for key, lab in [("servers", "发现服务器"), ("channels", "可用通道"),
                     ("mbps", "实时码率"), ("packets", "累计包数"),
                     ("dropped", "丢弃包"), ("zoom", "界面缩放")]:
        cell = tk.Frame(kpi_frame, bg=th.BG_ELEV, highlightbackground=th.BORDER,
                        highlightthickness=1)
        cell.pack(side="left", fill="x", expand=True, padx=4, pady=2)
        tk.Label(cell, text=lab, bg=th.BG_ELEV, fg=th.FG_MUTED,
                 font=(th.UI_FONT[0], 9)).pack(anchor="center", pady=(5, 0))
        v = tk.Label(cell, text="0", bg=th.BG_ELEV, fg=th.CYAN,
                     font=(th.UI_FONT[0], 15, "bold"))
        v.pack(anchor="center", pady=(0, 5))
        kpis[key] = v
    kpi_zoom = kpis["zoom"]

    # ---------------- 控制条 ----------------
    ctl = tk.Frame(content, bg=th.BG_CARD)
    ctl.pack(fill="x", pady=(2, 6))
    btn_start = ttk.Button(ctl, text="▶ 开始接收", style="Accent.TButton", width=14)
    btn_start.pack(side="left", padx=(6, 6))
    btn_stop = ttk.Button(ctl, text="■ 停止", style="Danger.TButton", width=10, state="disabled")
    btn_stop.pack(side="left", padx=4)
    btn_ov = ttk.Button(ctl, text="▣ 总览大屏", width=12)
    btn_ov.pack(side="left", padx=8)
    lbl_stat = tk.Label(ctl, text="就绪 · 正在后台自动发现服务器", bg=th.BG_CARD,
                        fg=th.FG_MUTED, font=th.UI_FONT)
    lbl_stat.pack(side="left", padx=12)

    # ---------------- 日志 ----------------
    log_card = th.card(content, "运行日志 / 实时状态")
    log_card.pack(fill="both", expand=True)
    txt_log = th.stat_text(log_card, height=4)
    txt_log.pack(fill="both", expand=True, padx=2, pady=2)

    # ---------------- 底部状态条（同样支持总览与自动缩放） ----------------
    bottom = tk.Frame(content, bg=th.BG_CARD, highlightbackground=th.BORDER,
                      highlightthickness=1)
    # side=bottom + before=发现卡片：先分配底部空间，窗口变小也不会把状态条挤出可视区
    bottom.pack(side="bottom", fill="x", pady=(6, 0), before=disc_card)
    btn_ov2 = ttk.Button(bottom, text="▣ 总览大屏", width=12)
    btn_ov2.pack(side="left", padx=6, pady=4)
    lbl_bottom = tk.Label(bottom, text="发现 0 台 · 0 通道 · 0.00 Mbps",
                          bg=th.BG_CARD, fg=th.CYAN, font=th.UI_FONT)
    lbl_bottom.pack(side="left", padx=10)
    lbl_zoom2 = tk.Label(bottom, text="自动缩放 100%", bg=th.BG_CARD,
                         fg=th.FG_MUTED, font=th.UI_FONT)
    lbl_zoom2.pack(side="right", padx=8)
    cb_zoom2 = ttk.Combobox(bottom, textvariable=v_zoom2, values=ZOOMS,
                            width=8, state="readonly")
    cb_zoom2.pack(side="right", padx=3)
    cb_zoom2.bind("<<ComboboxSelected>>", lambda e: on_zoom(src=v_zoom2))
    tk.Label(bottom, text="底部缩放", bg=th.BG_CARD, fg=th.FG_MUTED,
             font=th.UI_FONT).pack(side="right")

    mgr = [None]
    auto_state = {"filled": False}
    disc = LD.DiscoveryClient(on_change=lambda: root.after(0, refresh_discovery),
                              on_log=lambda m: root.after(0, log, m))
    log_lamp = {"on": False}

    def log(msg):
        try:
            txt_log.insert("end", msg + "\n")
            txt_log.see("end")
            lines = int(txt_log.index("end-1c").split(".")[0])
            if lines > 300:                # 限制日志行数，长时间运行不涨内存
                txt_log.delete("1.0", "100.0")
        except Exception:
            pass

    def current_cfg():
        return dict(ffmpeg=ff, mode=v_mode.get(), group=v_group.get().strip(),
                    port=int(v_port.get() or DEFAULT_PORT), unicast=v_uni.get().strip(),
                    iface=v_iface.get().strip() or auto_iface_ip(),
                    http_url=v_httpurl.get().strip(),
                    play=v_play.get(), record=v_recpath.get().strip() if v_rec.get() else "",
                    quality=v_quality.get(), noaudio=v_noaudio.get(),
                    low_cpu=v_lowcpu.get())

    def fill_from(srv, ch):
        """地址自动填入：发现的 (服务器, 通道) → 全部输入框，一次填入不用重复设置。"""
        c = LD.apply_to_config(srv, ch, current_cfg())
        v_group.set(c["group"])
        v_port.set(str(c["port"]))
        v_uni.set(c["unicast"])
        v_iface.set(c["iface"])
        v_httpurl.set(c["http_ts"])
        v_server_ip.set(c["server_ip"])
        v_server_port.set(str(c["server_http_port"]))
        v_mode.set(c["mode"])
        auto_state["filled"] = True
        log("[自动填入] %s  ←  %s:%s  组播 %s:%s  单播 %s  %s" %
            (c["channel_key"], c["server_ip"], c["server_http_port"],
             c["group"], c["port"], c["unicast"], c["http_ts"]))

    def refresh_discovery():
        try:
            tv.delete(*tv.get_children())
            row_map.clear()
            servers = disc.snapshot()
            rows = disc.all_channels()
            for s, ch in rows:
                iid = "r%d" % len(row_map)
                vals = (s.get("name", "AI-VOX3"), "%s:%s" % (s.get("ip"), s.get("http_port")),
                        ch.get("key"), "udp://@%s:%s" % (ch.get("group"), ch.get("port")),
                        ch.get("unicast"), s.get("via"), "%ss" % s.get("last_seen"))
                tv.insert("", "end", iid=iid, values=vals)
                row_map[iid] = (s, ch)
            lbl_disc.config(text="发现 %d 台服务器 / %d 个通道" % (len(servers), len(rows)))
            kpis["servers"].config(text=str(len(servers)))
            kpis["channels"].config(text=str(len(rows)))
            # 底部状态条与顶部总览同源，未开始接收时也显示发现结果
            if not mgr[0]:
                lbl_bottom.config(text="发现 %d 台 · %d 通道 · 0.00 Mbps" %
                                        (len(servers), len(rows)))
            if not log_lamp["on"]:
                th.set_lamp(header, th.CYAN)
                log_lamp["on"] = True
            # 只发现一个通道时自动填入，真正「打开即用、无需手抄地址、不需重复设置」
            if len(rows) == 1 and not auto_state["filled"] and not mgr[0]:
                fill_from(*rows[0])
        except Exception as e:
            log("[发现] 刷新失败: %s" % e)

    def apply_selected(_=None):
        sel = tv.selection()
        if not sel or sel[0] not in row_map:
            messagebox.showinfo(APP_TITLE, "请先在上方列表中选择一台服务器的一个通道。")
            return
        fill_from(*row_map[sel[0]])
        th.set_lamp(header, th.GREEN)

    tv.bind("<<TreeviewSelect>>", apply_selected)
    btn_fill.config(command=apply_selected)
    btn_probe.config(command=lambda: (disc.probe(), log("[发现] 已发送组播/广播探测包")))

    def probe_unicast():
        ip = v_probe_ip.get().strip()
        if not ip:
            messagebox.showinfo(APP_TITLE, "请输入要探测的服务器 IP（跨网段时用）。")
            return
        port = v_probe_port.get().strip() or "8090"
        log("[发现] 单播探测 %s:%s …" % (ip, port))

        def work():
            disc.probe(ip)
            ok = disc.http_probe(ip, port)
            root.after(0, lambda: log("[发现] %s 单播探测%s" %
                                      (ip, "成功，地址已自动填入" if ok else "无应答（检查 IP/端口/防火墙）")))
            if ok:
                root.after(0, refresh_discovery)
        threading.Thread(target=work, daemon=True).start()

    btn_uni.config(command=probe_unicast)

    def show_overview():
        """顶部与底部「总览大屏」按钮共用：一步直达总览，不需要二次切换。"""
        try:
            ov_card.configure(text="④ 接收总览 · Dashboard ★ 当前显示")
            th.set_lamp(header, th.GREEN)
            lbl_stat.config(text="总览大屏：发现 %s 台 / %s 通道 / 缩放 %s" %
                                 (kpis["servers"].cget("text"),
                                  kpis["channels"].cget("text"),
                                  kpi_zoom.cget("text")))
        except Exception:
            pass

    btn_ov.config(command=show_overview)
    btn_ov2.config(command=show_overview)
    btn_ov_top.config(command=show_overview)

    def on_start():
        cfg = current_cfg()
        if cfg["mode"] == "http" and not cfg["http_url"]:
            messagebox.showerror(APP_TITLE, "HTTP 直拉模式需要填写 HTTP 地址（可从发现列表自动填入）。")
            return
        m = ReceiverManager(cfg, on_log=log)
        try:
            m.start()
        except Exception as e:
            messagebox.showerror(APP_TITLE, "启动失败: " + str(e))
            return
        mgr[0] = m
        th.set_lamp(header, th.GREEN)
        btn_start.config(state="disabled")
        btn_stop.config(state="normal")
        log("[系统] 接收已启动，模式=%s 画质=%s 低资源=%s" %
            (cfg["mode"], cfg["quality"], cfg["low_cpu"]))

    def on_stop():
        if mgr[0]:
            mgr[0].stop()
            mgr[0] = None
        th.set_lamp(header, th.CYAN if disc.snapshot() else th.FG_MUTED)
        btn_start.config(state="normal")
        btn_stop.config(state="disabled")
        lbl_stat.config(text="已停止")

    btn_start.config(command=on_start)
    btn_stop.config(command=on_stop)

    def tick():
        """统计刷新降频到 1 秒，UI 更新成本极低。"""
        if mgr[0]:
            st = mgr[0].stats()
            parts = ["%s %.0fs %.2fMbps %d包" % (k, s["seconds"], s["mbps"], s["packets"])
                     for k, s in st.items()]
            lbl_stat.config(text=" | ".join(parts) if parts else "HTTP 直拉播放中")
            mbps = sum(s["mbps"] for s in st.values())
            pkts = sum(s["packets"] for s in st.values())
            drop = sum(s["dropped"] for s in st.values())
            kpis["mbps"].config(text="%.2f" % mbps)
            kpis["packets"].config(text=str(pkts))
            kpis["dropped"].config(text=str(drop))
            lbl_bottom.config(text="发现 %s 台 · %s 通道 · %.2f Mbps · %d 包" %
                                    (kpis["servers"].cget("text"),
                                     kpis["channels"].cget("text"), mbps, pkts))
        root.after(1000, tick)

    disc.start()
    refresh_discovery()

    def local_http_probe():
        """同机部署（服务器与接收端在同一台 PC）时立即发现，不必等组播周期。"""
        for host in ("127.0.0.1", LD.primary_ip()):
            for p in ("8090", "8080", v_server_port.get()):
                try:
                    if disc.http_probe(host, p):
                        return
                except Exception:
                    pass

    threading.Thread(target=local_http_probe, daemon=True,
                     name="rx-local-http-discovery").start()
    scaler.snapshot()          # 把新建控件纳入自动缩放
    root.after(1000, tick)
    root.protocol("WM_DELETE_WINDOW", lambda: (
        on_stop() if mgr[0] else None, disc.stop(), root.destroy()))
    log("[系统] 接收端 v4 就绪：后台自动发现已开启（组播 %s:%d）" %
        (LD.DISCOVERY_GROUP, LD.DISCOVERY_PORT))
    root.mainloop()


# ============================================================================= 参数
def build_parser():
    ap = argparse.ArgumentParser(description="AI-VOX3 音视频接收端 v4（局域网自动发现）")
    ap.add_argument("--mode", choices=["multicast", "unicast", "both", "http"], default="both")
    ap.add_argument("--group", default=DEFAULT_GROUP)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--unicast", default="0.0.0.0:6001")
    ap.add_argument("--iface", default="")
    ap.add_argument("--record", default="")
    ap.add_argument("--seconds", type=int, default=0)
    ap.add_argument("--noplay", action="store_true")
    ap.add_argument("--noaudio", action="store_true", help="关闭音频解码，进一步省 CPU")
    ap.add_argument("--quality", choices=tuple(QUALITY_PRESETS), default=DEFAULT_QUALITY)
    ap.add_argument("--no-lowcpu", action="store_true", help="关闭低资源播放参数")
    ap.add_argument("--http-url", default="", help="HTTP-TS 直拉地址（最省 PC 资源）")
    ap.add_argument("--discover", type=int, default=0, metavar="SEC",
                    help="仅扫描局域网 N 秒并打印发现的服务器与地址，然后退出")
    ap.add_argument("--list-ffmpeg", action="store_true")
    ap.add_argument("--nogui", action="store_true")
    return ap


def main():
    args = build_parser().parse_args()
    if args.discover > 0:
        return run_discover_cli(args.discover)
    if args.nogui or args.list_ffmpeg or args.seconds > 0 or args.record:
        return run_cli(args)
    run_gui()
    return 0


if __name__ == "__main__":
    sys.exit(main())
