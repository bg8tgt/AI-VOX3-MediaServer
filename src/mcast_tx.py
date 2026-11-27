#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI-VOX3 组播发送端（Windows）—— 与 ESP32 音频网关固件协议完全一致
=====================================================================================
把本机麦克风 / 立体声混音（Stereo Mix）采集下来，按 ESP32 固件 app_stream.h 的
相同格式打成 RTP 包，通过 UDP 组播发出去，供现有 PC 接收端 / ESP32 网络收音机
/ ffplay / VLC 收听。

流格式（与固件 0.9.7+ 完全一致，可互通）：
  - 传输      UDP 组播 239.255.42.99 : 5004
  - 封装      RTP v2，PT=96（SDP: a=rtpmap:96 L16/48000/1）
  - 载荷      L16（16bit 线性 PCM），网络字节序【大端】，【单声道】，48000 Hz
  - 分包      480 帧/包 = 10ms = 960B 净荷；RTP 头 12B，整包 972B（< MTU 不分片）
  - 下混      立体声 (L+R)/2 → 单声道（与固件 RTP 通道一致）
  - 时间戳    每包 += 480；序号自增；SSRC 随机；TTL=1；关组播回环；绑定出口网卡

依赖：只用 Python 标准库（ctypes/socket/struct/wave/threading/tkinter/argparse）。
播放端见同项目 dev/pc/mcast_player.py。

用法：
  python mcast_tx.py                          # 图形界面
  python mcast_tx.py --list-devices           # 列出音频输入设备
  python mcast_tx.py --test-tone --seconds 10 # 无麦克风时用 1kHz 测试音验证协议
  python mcast_tx.py --nogui --seconds 30 --device 0 --iface 172.16.1.112
  python mcast_tx.py --nogui --device 0 --gain 120 --group 239.255.42.99 --port 5004

其它参数：--rate 48000 --iface <本机网卡IP> --gain 0..300 --device N --seconds N
"""

import argparse
import ctypes
import math
import os
import queue
import random
import socket
import struct
import sys
import threading
import time

# PyInstaller --noconsole 打包后 stdout/stderr 可能为 None，任何 print 都会抛异常直接崩。
# 先兜底到 devnull（这是 PC 接收端踩过的坑 #1，别回退）。
try:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# ----------------------------------------------------------------------------- 常量
DEFAULT_GROUP = "239.255.42.99"
DEFAULT_PORT = 5004
DEFAULT_RATE = 48000
DEFAULT_TTL = 1
RTP_PT = 96
RTP_HEADER_LEN = 12


def frames_per_packet(rate):
    """10ms 的采样帧数。48000 -> 480（与固件 RTP_FRAMES_PER_PKT 一致）。"""
    return max(1, int(rate) // 100)


def auto_iface_ip():
    """挑本机出口网卡 IP（多网卡必须与实际连交换机的网卡一致，否则组播发不出去）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))  # 只为让系统选出默认路由出口，不真发数据
        return s.getsockname()[0]
    except Exception:
        return "0.0.0.0"
    finally:
        s.close()


# ============================================================================= winmm 声明
WAVE_FORMAT_PCM = 1
WHDR_DONE = 0x00000001
CALLBACK_NULL = 0
WAVE_MAPPER = -1
MMSYSERR_NOERROR = 0


class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [("wFormatTag", ctypes.c_ushort), ("nChannels", ctypes.c_ushort),
                ("nSamplesPerSec", ctypes.c_uint), ("nAvgBytesPerSec", ctypes.c_uint),
                ("nBlockAlign", ctypes.c_ushort), ("wBitsPerSample", ctypes.c_ushort),
                ("cbSize", ctypes.c_ushort)]


class WAVEHDR(ctypes.Structure):
    _fields_ = [("lpData", ctypes.c_char_p), ("dwBufferLength", ctypes.c_uint),
                ("dwBytesRecorded", ctypes.c_uint), ("dwUser", ctypes.c_void_p),
                ("dwFlags", ctypes.c_uint), ("dwLoops", ctypes.c_uint),
                ("lpNext", ctypes.c_void_p), ("reserved", ctypes.c_void_p)]


class WAVEINCAPSW(ctypes.Structure):
    _fields_ = [("wMid", ctypes.c_ushort), ("wPid", ctypes.c_ushort),
                ("vDriverVersion", ctypes.c_uint), ("szPname", ctypes.c_wchar * 32),
                ("dwFormats", ctypes.c_uint), ("wChannels", ctypes.c_ushort),
                ("wReserved1", ctypes.c_ushort)]


_winmm = ctypes.windll.winmm
_winmm.waveInGetNumDevs.restype = ctypes.c_uint
_winmm.waveInGetNumDevs.argtypes = []
_winmm.waveInGetDevCapsW.argtypes = [ctypes.c_uint, ctypes.POINTER(WAVEINCAPSW), ctypes.c_uint]
_winmm.waveInOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint,
                              ctypes.POINTER(WAVEFORMATEX), ctypes.c_void_p,
                              ctypes.c_void_p, ctypes.c_uint]
_winmm.waveInOpen.restype = ctypes.c_uint
_winmm.waveInPrepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), ctypes.c_uint]
_winmm.waveInUnprepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), ctypes.c_uint]
_winmm.waveInAddBuffer.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), ctypes.c_uint]
_winmm.waveInStart.argtypes = [ctypes.c_void_p]
_winmm.waveInStop.argtypes = [ctypes.c_void_p]
_winmm.waveInReset.argtypes = [ctypes.c_void_p]
_winmm.waveInClose.argtypes = [ctypes.c_void_p]


def list_input_devices():
    """返回 [(序号, 名称)]，供 GUI/CLI 选择。"""
    out = []
    try:
        n = _winmm.waveInGetNumDevs()
        for i in range(n):
            caps = WAVEINCAPSW()
            if _winmm.waveInGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == MMSYSERR_NOERROR:
                out.append((i, caps.szPname))
            else:
                out.append((i, "(未知)"))
    except Exception as e:
        print("[设备] 枚举输入设备失败:", e)
    return out


# ============================================================================= RTP 发送引擎
class SenderStats:
    def __init__(self):
        self.reset()

    def reset(self):
        self.pkts = 0
        self.bytes = 0
        self.errs = 0
        self.seq = 0
        self.ts = 0
        self.ssrc = 0
        self.t0 = None
        self.peak = 0
        self.nframes = 0
        self.jit_max_us = 0
        self.jit_sum_us = 0.0
        self.jit_n = 0
        self.last_send_perf = None
        self.last_rx_perf = None
        self.mono_peak_win = 0

    def running_seconds(self):
        return (time.perf_counter() - self.t0) if self.t0 else 0.0

    def kbps(self):
        el = max(1e-6, self.running_seconds())
        return self.bytes * 8.0 / el / 1000.0

    def audio_seconds(self, rate):
        return self.nframes / float(rate)

    def jitter_avg_us(self):
        return self.jit_sum_us / self.jit_n if self.jit_n else 0.0


class RtpSenderEngine:
    """RTP 发送引擎：输入 s16le PCM（单/双声道），下混 + 大端 L16 + RTP 发包。
    支持两种目标：组播（默认，与 ESP32 固件一致）与单播（点对点 UDP）。"""

    def __init__(self, group, port, iface, rate, ttl, gain=100.0, on_error=None,
                 unicast=None):
        self.group = group
        self.unicast = unicast or None            # 单播目标 IP；None=组播模式
        self.port = int(port)
        self.iface = iface or auto_iface_ip()
        self.rate = int(rate)
        self.ttl = int(ttl)
        self.gain = float(gain) / 100.0
        self.on_error = on_error
        self.fpp = frames_per_packet(self.rate)
        self.stats = SenderStats()
        self.sock = None
        self.dst = None
        self._gain_changed = threading.Event()

    @property
    def target_text(self):
        return (f"{self.unicast}:{self.port}（单播）" if self.unicast
                else f"{self.group}:{self.port}（组播）")

    def open(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            if not self.unicast:
                # 组播模式：TTL=1、关回环、显式绑定出口网卡（与固件一致）
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, struct.pack("B", self.ttl & 0xFF))
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, struct.pack("B", 0))
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.iface))
            # 单播模式不需要组播选项：直接发到对端 IP，走系统默认路由即可
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 16)
            except Exception:
                pass
            self.sock = s
            self.dst = ((self.unicast or self.group), self.port)
            st = self.stats
            st.reset()
            st.seq = random.randint(0, 0xFFFF)
            st.ts = random.randint(0, 0xFFFFFFFF)
            st.ssrc = random.randint(1, 0xFFFFFFFF)
            st.t0 = time.perf_counter()
            return True
        except Exception as e:
            msg = f"加入组播失败：{e}（本机网卡IP {self.iface} 是否正确？多网卡必填）"
            if self.on_error:
                self.on_error(msg)
            print("[发送]", msg)
            return False

    def set_gain(self, percent):
        self.gain = max(0.0, min(3.0, float(percent) / 100.0))

    def _report_err(self, e):
        self.stats.errs += 1
        if self.stats.errs <= 3 and self.on_error:
            self.on_error(f"发包错误：{e}")

    def push(self, pcm_le, channels):
        """推入一帧 s16le PCM（小端）。channels=2 时下混单声道。按 fpp 帧切包发送。"""
        if not pcm_le or not self.sock:
            return
        st = self.stats
        frame_bytes_ch = 2 * channels
        total_frames = len(pcm_le) // frame_bytes_ch
        if total_frames <= 0:
            return
        # 用 array 高效解析小端 s16
        import array
        arr = array.array("h")
        arr.frombytes(pcm_le[:total_frames * frame_bytes_ch])
        if sys.byteorder != "little":
            arr.byteswap()
        g = self.gain
        # 逐包处理，保证每包正好 fpp 帧（不足 fpp 的尾块丢弃，保持节拍与序号连续）
        pos = 0
        while pos + self.fpp <= total_frames:
            mono = []
            pk = 0
            if channels == 2:
                for i in range(pos, pos + self.fpp):
                    v = (arr[i * 2] + arr[i * 2 + 1]) // 2
                    v = int(v * g)
                    if v > 32767:
                        v = 32767
                    elif v < -32768:
                        v = -32768
                    av = -v if v < 0 else v
                    if av > pk:
                        pk = av
                    mono.append(v)
            else:
                for i in range(pos, pos + self.fpp):
                    v = int(arr[i] * g)
                    if v > 32767:
                        v = 32767
                    elif v < -32768:
                        v = -32768
                    av = -v if v < 0 else v
                    if av > pk:
                        pk = av
                    mono.append(v)
            pos += self.fpp
            self._send_packet(mono, pk)
            st.mono_peak_win = max(st.mono_peak_win, pk)

    def _send_packet(self, mono_samples, peak):
        """构造 RTP 包：12B 头 + 大端 L16 单声道载荷，sendto 组播。"""
        st = self.stats
        n = len(mono_samples)
        pkt = bytearray(RTP_HEADER_LEN + n * 2)
        pkt[0] = 0x80
        pkt[1] = RTP_PT
        struct.pack_into("!H", pkt, 2, st.seq & 0xFFFF)
        struct.pack_into("!I", pkt, 4, st.ts & 0xFFFFFFFF)
        struct.pack_into("!I", pkt, 8, st.ssrc & 0xFFFFFFFF)
        # L16 网络字节序 = 大端，逐样本写入（ESP32 固件同样处理）
        struct.pack_into("!" + "h" * n, pkt, RTP_HEADER_LEN, *mono_samples)
        try:
            self.sock.sendto(bytes(pkt), self.dst)
            st.pkts += 1
            st.bytes += len(pkt)
            st.nframes += n
            st.peak = max(st.peak, peak)
            # 发包节拍体检：相邻 send 实际间隔相对 10ms 的偏差（µs）
            now = time.perf_counter()
            if st.last_send_perf is not None:
                d = abs((now - st.last_send_perf) - (self.fpp / float(self.rate))) * 1e6
                if d > st.jit_max_us:
                    st.jit_max_us = d
                st.jit_sum_us += d
                st.jit_n += 1
            st.last_send_perf = now
        except Exception as e:
            self._report_err(e)
        st.seq = (st.seq + 1) & 0xFFFF
        st.ts = (st.ts + self.fpp) & 0xFFFFFFFF

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None


# ============================================================================= 音频采集源
class MicSource(threading.Thread):
    """waveIn 采集：轮询 WHDR_DONE 方式（与 PC 接收端 waveOut 同理，避开回调 ABI 坑）。"""

    def __init__(self, engine, device, rate, buffers=8, on_error=None):
        super().__init__(daemon=True)
        self.engine = engine
        self.device = device
        self.rate = int(rate)
        self.buffers = buffers
        self.on_error = on_error
        self.running = True
        self.h = ctypes.c_void_p()
        self._hdrs = []
        self._bufs = []
        self.channels = 2
        self.block_align = 4
        self.block_frames = max(1, self.rate // 100)  # 10ms/块
        self.message = ""
        self.started_ok = False

    def _fail(self, msg):
        self.message = msg
        if self.on_error:
            self.on_error(msg)
        print("[采集]", msg)

    def _open_device(self):
        """优先 48k 立体声，失败退 48k 单声道。"""
        dev = self.device if self.device is not None and self.device >= 0 else WAVE_MAPPER
        for ch in (2, 1):
            fmt = WAVEFORMATEX(WAVE_FORMAT_PCM, ch, self.rate,
                               self.rate * ch * 2, ch * 2, 16, 0)
            rc = _winmm.waveInOpen(ctypes.byref(self.h), ctypes.c_uint(dev),
                                   ctypes.byref(fmt), None, None, CALLBACK_NULL)
            if rc == MMSYSERR_NOERROR:
                self.channels = ch
                self.block_align = ch * 2
                return True
        self._fail(f"打不开输入设备 {dev}（code {rc}）。用 --list-devices 查序号；"
                   f"声卡需支持 {self.rate}Hz/16bit。")
        return False

    def open(self):
        if not self._open_device():
            return False
        block_bytes = self.block_frames * self.block_align
        for _ in range(self.buffers):
            b = ctypes.create_string_buffer(block_bytes)
            hdr = WAVEHDR(lpData=ctypes.cast(b, ctypes.c_char_p),
                          dwBufferLength=block_bytes, dwBytesRecorded=0,
                          dwUser=None, dwFlags=0, dwLoops=0, lpNext=None, reserved=None)
            prc = _winmm.waveInPrepareHeader(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
            if prc != MMSYSERR_NOERROR:
                self._fail(f"prepareHeader 失败 code={prc}")
                return False
            self._bufs.append(b)
            self._hdrs.append(hdr)
        for hdr in self._hdrs:
            arc = _winmm.waveInAddBuffer(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
            if arc != MMSYSERR_NOERROR:
                self._fail(f"addBuffer 失败 code={arc}")
                return False
        src = _winmm.waveInStart(self.h)
        if src != MMSYSERR_NOERROR:
            self._fail(f"waveInStart 失败 code={src}")
            return False
        self.started_ok = True
        return True

    def run(self):
        while self.running:
            progressed = False
            for hdr in self._hdrs:
                if not self.running:
                    break
                if (hdr.dwFlags & WHDR_DONE) and hdr.dwBytesRecorded >= self.block_align:
                    n = hdr.dwBytesRecorded
                    data = bytes(hdr.lpData[:n])
                    hdr.dwBytesRecorded = 0
                    _winmm.waveInAddBuffer(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
                    self.engine.push(data, self.channels)
                    progressed = True
            if not progressed:
                time.sleep(0.001)
        self._cleanup()

    def stop(self):
        self.running = False

    def _cleanup(self):
        try:
            if self.h:
                _winmm.waveInStop(self.h)
                _winmm.waveInReset(self.h)
                for hdr in self._hdrs:
                    _winmm.waveInUnprepareHeader(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
                _winmm.waveInClose(self.h)
                self.h = ctypes.c_void_p()
        except Exception:
            pass


class ToneSource(threading.Thread):
    """1kHz 测试音源：无麦克风时验证 RTP 流格式/序号/时间戳/丢包，幅度 -6dBFS。"""

    def __init__(self, engine, rate, freq=1000.0):
        super().__init__(daemon=True)
        self.engine = engine
        self.rate = int(rate)
        self.freq = freq
        self.running = True
        self.fpp = frames_per_packet(self.rate)
        self.phase = 0.0

    def run(self):
        step = self.fpp / float(self.rate)  # 10ms
        nxt = time.perf_counter()
        amp = int(32767 * 0.5)  # -6 dBFS
        while self.running:
            nxt += step
            delay = nxt - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            elif delay < -step * 5:
                nxt = time.perf_counter()  # 落后太多，重新对齐，避免补包风暴
            vals = []
            for _ in range(self.fpp):
                vals.append(int(amp * math.sin(2 * math.pi * self.freq * self.phase / self.rate)))
                self.phase += 1
            self.engine._send_packet(vals, amp)

    def stop(self):
        self.running = False


# ============================================================================= GUI
def run_gui(args):
    import tkinter as tk
    from tkinter import ttk, filedialog
    import audio_devices as _ad
    import ui_theme as th

    root = tk.Tk()
    header, content = th.setup(root, "AI-VOX3 组播发送端",
                               "RTP / L16 音频推流  ·  组播 & 单播  ·  v2",
                               size="660x640", minsize=(620, 560))
    th.set_lamp(header, th.FG_MUTED)
    state = {"engine": None, "src": None, "running": False}

    # ---- 目标参数卡片 ----
    f1 = th.card(content, "RTP 目标")
    f1.pack(fill="x", pady=(0, 8))
    v_target = tk.StringVar(value="multicast")
    ttk.Radiobutton(f1, text="组播", variable=v_target, value="multicast").grid(row=0, column=0, padx=(4, 2), pady=4, sticky="w")
    ttk.Radiobutton(f1, text="单播(点对点)", variable=v_target, value="unicast").grid(row=0, column=1, padx=2, pady=4, sticky="w")
    v_group = tk.StringVar(value=args.group)
    v_unicast = tk.StringVar(value=args.unicast or "172.16.1.78")
    v_port = tk.StringVar(value=str(args.port))
    v_iface = tk.StringVar(value=args.iface or auto_iface_ip())
    e_group = ttk.Entry(f1, textvariable=v_group, width=17)
    e_unicast = ttk.Entry(f1, textvariable=v_unicast, width=17)
    for lab, widget, col in [("组播地址", e_group, 2), ("单播目标IP", e_unicast, 4)]:
        ttk.Label(f1, text=lab, style="Card.TLabel").grid(row=0, column=col, padx=(8, 4), pady=4, sticky="e")
        widget.grid(row=0, column=col + 1, pady=4, sticky="w")
    ttk.Label(f1, text="端口", style="Card.TLabel").grid(row=1, column=0, padx=(4, 4), pady=4, sticky="e")
    ttk.Entry(f1, textvariable=v_port, width=8).grid(row=1, column=1, pady=4, sticky="w")
    ttk.Label(f1, text="本机网卡IP", style="Card.TLabel").grid(row=1, column=2, padx=(8, 4), pady=4, sticky="e")
    e_iface = ttk.Entry(f1, textvariable=v_iface, width=17)
    e_iface.grid(row=1, column=3, pady=4, sticky="w")

    def sync_target():
        uni = v_target.get() == "unicast"
        e_group.config(state="disabled" if uni else "normal")
        e_unicast.config(state="normal" if uni else "disabled")
        e_iface.config(state="disabled" if uni else "normal")
    v_target.trace_add("write", lambda *_: sync_target())
    sync_target()

    # ---- 音频源卡片 ----
    f2 = th.card(content, "音频输入")
    f2.pack(fill="x", pady=(0, 8))
    v_mode = tk.StringVar(value="mic")
    ttk.Radiobutton(f2, text="麦克风 / 线路输入", variable=v_mode, value="mic").grid(row=0, column=0, padx=4, pady=4, sticky="w")
    ttk.Radiobutton(f2, text="1kHz 测试音（自测）", variable=v_mode, value="tone").grid(row=0, column=1, pady=4, sticky="w")
    devs = _ad.list_devices("input")
    dev_labels = [d.label for d in devs] or ["(无输入设备)"]
    v_dev = tk.StringVar()
    cb_dev = ttk.Combobox(f2, textvariable=v_dev, values=dev_labels, width=52, state="readonly")
    if devs:
        cb_dev.current(0)
    cb_dev.grid(row=1, column=0, columnspan=2, padx=4, pady=(2, 6), sticky="w")
    v_gain = tk.IntVar(value=int(args.gain))
    ttk.Label(f2, text="数字增益", style="Card.TLabel").grid(row=2, column=0, padx=4, sticky="e")
    tk.Scale(f2, from_=0, to=300, orient="horizontal", variable=v_gain, length=320,
             bg=th.BG_CARD, fg=th.FG, highlightbackground=th.BG_CARD, troughcolor=th.BG_ELEV,
             activebackground=th.CYAN,
             command=lambda v: state["engine"] and state["engine"].set_gain(int(v))).grid(row=2, column=1, sticky="w")
    ttk.Label(f2, text="%", style="Card.TLabel").grid(row=2, column=2, sticky="w")

    # ---- 电平卡片 ----
    f3 = th.card(content, "实时电平")
    f3.pack(fill="x", pady=(0, 8))
    canvas, bar, txt_db = th.meter(f3, height=28)
    canvas.pack(fill="x", padx=4, pady=4)

    # ---- 按钮条 ----
    btns = tk.Frame(content, bg=th.BG)
    btns.pack(fill="x", pady=(0, 8))
    btn_start = ttk.Button(btns, text="▶ 开始发送", style="Accent.TButton")
    btn_start.pack(side="left")
    btn_stop = ttk.Button(btns, text="■ 停止", style="Danger.TButton", state="disabled")
    btn_stop.pack(side="left", padx=8)
    lbl_msg = ttk.Label(btns, text="就绪", style="Muted.TLabel")
    lbl_msg.pack(side="left", padx=6)

    # ---- 统计卡片 ----
    f4 = th.card(content, "发送统计")
    f4.pack(fill="both", expand=True)
    stat_txt = th.stat_text(f4, height=9)
    stat_txt.pack(fill="both", expand=True, padx=4, pady=4)

    def on_error(msg):
        root.after(0, lambda: lbl_msg.config(text=msg))

    def start():
        try:
            port = int(v_port.get())
        except ValueError:
            lbl_msg.config(text="端口不合法")
            return
        uni = v_unicast.get().strip() if v_target.get() == "unicast" else None
        eng = RtpSenderEngine(v_group.get(), port, v_iface.get().strip(),
                              args.rate, args.ttl, v_gain.get(), on_error=on_error,
                              unicast=uni)
        if not eng.open():
            return
        if v_mode.get() == "tone":
            src = ToneSource(eng, args.rate)
            src.start()
        else:
            if not devs:
                lbl_msg.config(text="无可用输入设备；可选「1kHz 测试音」")
                eng.close()
                return
            sel = _ad.pick_index(v_dev.get(), "input")
            if sel is None:
                lbl_msg.config(text="所选设备未插入，请选带 [序号] 的设备")
                eng.close()
                return
            src = MicSource(eng, sel, args.rate, on_error=on_error)
            if not src.open():
                eng.close()
                return
            src.start()
        state.update(engine=eng, src=src, running=True)
        btn_start.config(state="disabled")
        btn_stop.config(state="normal")
        th.set_lamp(header, th.GREEN)
        lbl_msg.config(text=f"发送中 → {eng.target_text}"
                            + ("" if uni else f"（网卡 {v_iface.get()}）"))

    def stop():
        state["running"] = False
        if state["src"]:
            state["src"].stop()
        if state["engine"]:
            state["engine"].close()
        if state["src"] and state["src"].is_alive():
            state["src"].join(timeout=1.0)
        state.update(engine=None, src=None)
        btn_start.config(state="normal")
        btn_stop.config(state="disabled")
        th.set_lamp(header, th.FG_MUTED)
        lbl_msg.config(text="已停止")

    btn_start.config(command=start)
    btn_stop.config(command=stop)
    root.protocol("WM_DELETE_WINDOW", lambda: (stop(), root.destroy()))

    def tick():
        if state["running"] and state["engine"]:
            st = state["engine"].stats
            peak = st.mono_peak_win
            db = 20.0 * math.log10(peak / 32768.0) if peak > 0 else -99.0
            th.update_meter(canvas, bar, txt_db, max(0, db + 60), 60)
            txt_db.config(text=f"{db:6.1f} dBFS")
            st.mono_peak_win = int(st.peak * 0.6)
            stat_txt.delete("1.0", "end")
            stat_txt.insert("end", (
                f" RTP 包数       {st.pkts}\n"
                f" 字节 / 码率    {st.bytes} B  /  {st.kbps():.0f} kbps\n"
                f" 音频时长       {st.audio_seconds(args.rate):.2f} s\n"
                f" 运行时长       {st.running_seconds():.2f} s\n"
                f" 序号 / 时间戳  {st.seq}  /  {st.ts}\n"
                f" 节拍抖动       均 {st.jitter_avg_us():.0f} us  最大 {st.jit_max_us:.0f} us\n"
                f" 发包错误       {st.errs}\n"
                f" 格式           L16 BE / 单声道 / {args.rate} Hz / 10ms\n"
            ))
        root.after(200, tick)

    tick()
    root.mainloop()


# ============================================================================= CLI
def run_cli(args):
    eng = RtpSenderEngine(args.group, args.port, args.iface or auto_iface_ip(),
                          args.rate, args.ttl, args.gain,
                          on_error=lambda m: print("[错误]", m),
                          unicast=args.unicast or None)
    if not eng.open():
        return 1
    src = None
    if args.test_tone:
        src = ToneSource(eng, args.rate)
        src.start()
        label = "1kHz 测试音"
    else:
        dev = args.device if args.device is not None else 0
        src = MicSource(eng, dev, args.rate, on_error=lambda m: print("[错误]", m))
        if not src.open():
            eng.close()
            return 1
        src.start()
        label = f"设备 {dev}（{src.channels} 声道）"
    print(f"[发送] {label} → udp://{eng.target_text}"
          f"（L16 BE 单声道 {args.rate}Hz, 10ms/包）")
    t0 = time.perf_counter()
    try:
        while True:
            time.sleep(1.0)
            st = eng.stats
            print(f"  包 {st.pkts}  {st.kbps():.0f}kbps  音频 {st.audio_seconds(args.rate):.1f}s  "
                  f"节拍抖动 均{st.jitter_avg_us():.0f}/最大{st.jit_max_us:.0f}µs  发包错 {st.errs}")
            if args.seconds and time.perf_counter() - t0 >= args.seconds:
                break
    except KeyboardInterrupt:
        pass
    finally:
        src.stop()
        eng.close()
        if src.is_alive():
            src.join(timeout=1.0)
    st = eng.stats
    print(f"[完成] 共发 {st.pkts} 包 / {st.audio_seconds(args.rate):.2f}s 音频 / "
          f"发包错误 {st.errs} / 运行 {st.running_seconds():.2f}s")
    return 0


def main():
    ap = argparse.ArgumentParser(description="AI-VOX3 组播发送端（Windows，零依赖）")
    ap.add_argument("--group", default=DEFAULT_GROUP)
    ap.add_argument("--unicast", default="", help="单播目标IP（点对点UDP；不填=组播模式）")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--iface", default="", help="本机参与组播的网卡 IP（多网卡必填）")
    ap.add_argument("--rate", type=int, default=DEFAULT_RATE)
    ap.add_argument("--ttl", type=int, default=DEFAULT_TTL)
    ap.add_argument("--device", type=int, default=None, help="waveIn 输入设备序号（--list-devices 查）")
    ap.add_argument("--gain", type=float, default=100.0, help="数字增益 0..300%%")
    ap.add_argument("--seconds", type=float, default=0, help="发送 N 秒后自动停止，0=直到 Ctrl+C")
    ap.add_argument("--test-tone", action="store_true", help="用 1kHz 测试音代替麦克风（自测用）")
    ap.add_argument("--nogui", action="store_true", help="无界面命令行模式")
    ap.add_argument("--list-devices", action="store_true")
    args = ap.parse_args()

    if args.list_devices:
        devs = list_input_devices()
        if not devs:
            print("(未找到音频输入设备)")
        for i, n in devs:
            print(f"  {i}: {n}")
        return 0
    if args.nogui or args.seconds > 0 or args.test_tone:
        try:
            return run_cli(args)
        except Exception as e:
            print("命令行模式出错：", e)
            return 1
    try:
        run_gui(args)
    except Exception as e:
        print("图形界面启动失败：", e)
        print("可改用无界面： python mcast_tx.py --nogui --test-tone --seconds 10")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
