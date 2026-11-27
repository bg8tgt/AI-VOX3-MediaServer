#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
av_gateway.py —— AI-VOX3 多协议流媒体网关 v4（参照 SRS 架构）

一路输入 → 一次编码 → 多协议桥接分发。

输入源（--source）：
  test       内置 1kHz 音 + SMPTE 彩条
  capture    本机 DirectShow 摄像头 + 麦克风（含采集卡/HDMI/NDI Webcam）
  screen     电脑屏幕捕获（gdigrab 全屏/窗口/区域）+ 系统/麦克风音频
  camera     网络摄像头（海康/宇视/大华/TP-LINK/Axis 等 RTSP 预设）
  ndi        NDI 源接收（通过 dshow 的 "NDI Webcam Video" 通道）
  url        通用网络拉流（rtmp/rtsp/http/hls/udp/srt/m3u8）

输出（可多选，全部来自同一份编码数据）：
  multicast  UDP 组播 239.x:port
  unicast    UDP 单播（多个目标逗号分隔）
  hls        HLS HTTP 拉流 m3u8
  flv        HTTP-FLV 拉流（VLC/OBS/直播软件通用）
  rtmp       RTMP 推流到第三方（OBS/直播平台/SRS）
  srt        SRT 推流（低延迟公网）
  ndi        NDI 发送（OBS obs-ndi / vMix 直接发现）
  record     本地录制 TS

用法：
  python av_gateway.py --list-devices
  python av_gateway.py --source test --out multicast,flv --seconds 20
  python av_gateway.py --source camera --brand hikvision --ip 192.168.1.64 --user admin --pwd 12345 --out both
  python av_gateway.py --source screen --out flv,rtmp --rtmp-url rtmp://.../live/key
  python av_gateway.py            # 无参数启动科技风 GUI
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
from av_server import find_ffmpeg, find_ffplay, auto_iface_ip, dshow_devices
import camera_presets

APP_TITLE = "AI-VOX3 多协议流媒体网关"
DEFAULT_GROUP = "239.255.43.100"
DEFAULT_PORT = 6000
DEFAULT_UNICAST = "127.0.0.1:6001"
DEFAULT_HLS_PORT = 8088
DEFAULT_FLV_PORT = 8091
CREATE_NO_WINDOW = 0x08000000

INPUTS = [
    ("test", "内置测试流 (1kHz+彩条)"),
    ("capture", "本机采集 (摄像头/采集卡/HDMI)"),
    ("screen", "电脑屏幕捕获"),
    ("camera", "网络摄像头 (海康/宇视/大华…)"),
    ("ndi", "NDI 源接收"),
    ("url", "通用网络拉流 URL"),
]

OUTPUTS = [
    ("multicast", "UDP 组播"),
    ("unicast", "UDP 单播"),
    ("hls", "HLS (m3u8)"),
    ("flv", "HTTP-FLV"),
    ("rtmp", "RTMP 推流"),
    ("srt", "SRT 推流"),
    ("ndi", "NDI 发送"),
    ("record", "本地录制"),
]


# ============================================================================= 统计
class GatewayStats:
    def __init__(self):
        self.t0 = time.perf_counter()
        self.ts_bytes = 0
        self.udp_packets = 0
        self.clients = {}
        self.lock = threading.Lock()

    def add(self, nbytes, packets=0):
        with self.lock:
            self.ts_bytes += nbytes
            self.udp_packets += packets

    def snapshot(self):
        el = time.perf_counter() - self.t0
        with self.lock:
            b, p = self.ts_bytes, self.udp_packets
        return {"seconds": el, "mbps": (b * 8 / el / 1e6) if el > 0 else 0.0,
                "mb": b / 1048576.0, "packets": p}


# ============================================================================= 引擎
class StreamGateway:
    """一路编码，多协议分发。"""

    def __init__(self, cfg, on_log=None):
        self.cfg = cfg
        self.on_log = on_log or (lambda s: None)
        self.proc = None
        self.stop_evt = threading.Event()
        self.stats = GatewayStats()
        self.targets = []
        self.socks = []
        self.workers = []          # 附加输出进程/服务
        self.httpd = None
        self.flv_srv = None
        self.ndi_sender = None
        self._last_err = ""

    def log(self, s):
        self.on_log(s)

    # ---------------------------------------------------------------- 输入构建
    def _build_ffmpeg_input(self):
        """返回 ffmpeg 输入参数列表（不含输出）。"""
        c = self.cfg
        src = c["source"]
        if src == "test":
            v = "testsrc2=size=%dx%d:rate=%d" % (int(c["width"]), int(c["height"]), int(c["fps"]))
            a = "sine=frequency=1000:sample_rate=48000"
            return ["-f", "lavfi", "-i", v, "-f", "lavfi", "-i", a]
        if src == "capture":
            args = []
            cam = c.get("camera", "").strip()
            mic = c.get("mic", "").strip()
            # 原生设备（采集卡/HDMI/NDI Webcam）优先用 device 名
            dev = c.get("vdevice", "").strip()
            if dev and dev != "（无）":
                args += ["-f", "dshow", "-i", "video=" + dev]
                if mic and mic != "（无）":
                    args += ["-f", "dshow", "-i", "audio=" + mic]
                else:
                    args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
                return args
            if cam and cam != "（无）":
                args += ["-f", "dshow", "-i", "video=" + cam]
                if mic and mic != "（无）":
                    args += ["-f", "dshow", "-i", "audio=" + mic]
                else:
                    args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
                return args
            raise RuntimeError("本机采集需选择摄像头/采集卡或麦克风")
        if src == "screen":
            mode = c.get("screen_mode", "desktop")
            args = ["-f", "gdigrab", "-framerate", str(int(c["fps"]))]
            if mode == "window":
                args += ["-i", "title=" + c.get("window_title", "")]
            elif mode == "region":
                try:
                    x, y, w, h = [int(v) for v in c.get("screen_region", "0,0,1280,720").split(",")]
                except Exception:
                    x, y, w, h = 0, 0, 1280, 720
                args += ["-offset_x", str(x), "-offset_y", str(y),
                         "-video_size", "%dx%d" % (w, h), "-i", "desktop"]
            else:
                args += ["-i", "desktop"]
            # 音频：麦克风 / 立体声混音 / 静音
            aud = c.get("screen_audio", "none")
            if aud and aud != "none":
                args += ["-f", "dshow", "-i", "audio=" + aud]
            else:
                args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            return args
        if src == "camera":
            url = c.get("camera_url", "").strip()
            if not url:
                url = camera_presets.build_url(
                    brand=c.get("brand", "hikvision"), ip=c.get("ip", ""),
                    user=c.get("user", ""), pwd=c.get("pwd", ""), port=c.get("rtsp_port"),
                    channel=int(c.get("channel", 1) or 1), stream=c.get("stream", "main"),
                    use_ipc=bool(c.get("use_ipc", False)),
                    auth=c.get("auth", "digest"))
            if not url or "://" not in url:
                raise RuntimeError("摄像头 URL 为空或非法，请填写 IP")
            self.cfg["resolved_camera_url"] = url
            self.log("[摄像头] " + url.replace(c.get("pwd", ""), "***" if c.get("pwd") else ""))
            transport = ["-rtsp_transport", "tcp"]
            # 摄像头多数无音频，补静音保证 TS 里有音轨
            return transport + ["-i", url, "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono"]
        if src == "ndi":
            # 通过 NDI 官方 DirectShow 捕获通道接收
            ndidev = c.get("ndi_device", "").strip()
            if not ndidev or ndidev == "（无）":
                raise RuntimeError("未选择 NDI 源，请先刷新并选择")
            args = ["-f", "dshow", "-i", "video=" + ndidev]
            ndaudio = c.get("ndi_audio", "").strip()
            if ndaudio and ndaudio != "（无）":
                args += ["-f", "dshow", "-i", "audio=" + ndaudio]
            else:
                args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            self.log("[NDI] 接收源: " + ndidev)
            return args
        if src == "url":
            url = c.get("url", "").strip()
            if not url:
                raise RuntimeError("请填写拉流 URL")
            # 探测是否含音频较复杂，统一补静音音轨以保证统一 map
            return ["-i", url, "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono"]
        raise RuntimeError("未知输入源: " + str(src))

    def _encode_cmd(self):
        c = self.cfg
        ff = c["ffmpeg"]
        cmd = [ff, "-hide_banner", "-loglevel", "warning", "-y"]
        if c.get("realtime", True) and c["source"] in ("test", "url", "camera"):
            cmd += ["-re"]
        cmd += self._build_ffmpeg_input()
        vcodec = c.get("vcodec", "libx264")
        cmd += ["-c:v", vcodec, "-preset", "ultrafast", "-tune", "zerolatency",
                "-pix_fmt", "yuv420p",
                "-x264-params", "keyint=%d:repeat-headers=1" % max(10, int(c["fps"]) * 2),
                "-b:v", "%dk" % int(c["vbitrate"])]
        cmd += ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]
        cmd += ["-vf", "fps=%d,scale=%d:%d" % (int(c["fps"]), int(c["width"]), int(c["height"]))]
        if c.get("seconds", 0) and c["seconds"] > 0:
            cmd += ["-t", str(int(c["seconds"]))]
        cmd += ["-map", "0:v:0", "-map", "1:a:0", "-f", "mpegts", "pipe:1"]
        return cmd

    # ---------------------------------------------------------------- UDP 目标
    def _build_targets(self):
        c = self.cfg
        outs = c.get("outputs", [])
        targets = []
        if "multicast" in outs or "both" in outs:
            targets.append((c["group"], int(c["port"]), True))
        if "unicast" in outs or "both" in outs:
            for spec in c.get("unicast", "").split(","):
                spec = spec.strip()
                if not spec:
                    continue
                if ":" in spec:
                    ip, pt = spec.rsplit(":", 1)
                    targets.append((ip, int(pt), False))
                else:
                    targets.append((spec, int(c["port"]) + 1, False))
        self.targets = targets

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

    # ---------------------------------------------------------------- 附加输出
    def _start_hls(self):
        c = self.cfg
        hls_dir = c.get("hls_dir") or os.path.join(os.environ.get("TEMP", "."), "aivox3_hls")
        os.makedirs(hls_dir, exist_ok=True)
        for f in os.listdir(hls_dir):
            if f.endswith((".ts", ".m3u8")):
                try:
                    os.remove(os.path.join(hls_dir, f))
                except Exception:
                    pass
        ff = c["ffmpeg"]
        cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "mpegts",
               "-analyzeduration", "2000000", "-probesize", "2000000", "-i", "pipe:0",
               "-c", "copy", "-f", "hls", "-hls_time", "2", "-hls_list_size", "5",
               "-hls_flags", "delete_segments", os.path.join(hls_dir, "live.m3u8")]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        self.workers.append(("hls", p))
        import functools, http.server
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=hls_dir)
        try:
            self.httpd = http.server.ThreadingHTTPServer(("0.0.0.0", int(c.get("hls_port", 8088))), handler)
            threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
            self.log("[HLS] http://<本机IP>:%d/live.m3u8" % int(c.get("hls_port", 8088)))
        except Exception as e:
            self.log("[HLS HTTP] 端口占用: " + str(e))

    def _start_flv(self):
        from flv_relay import FlvHttpServer
        c = self.cfg
        self.flv_srv = FlvHttpServer(int(c.get("flv_port", DEFAULT_FLV_PORT))).start()
        ff = c["ffmpeg"]
        cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "mpegts",
               "-analyzeduration", "2000000", "-probesize", "2000000", "-i", "pipe:0",
               "-c", "copy", "-f", "flv", "pipe:1"]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        self.workers.append(("flv", p))
        threading.Thread(target=self._pump_flv, args=(p,), daemon=True).start()
        self.log("[HTTP-FLV] " + self.flv_srv.url())

    def _pump_flv(self, p):
        try:
            while not self.stop_evt.is_set():
                data = p.stdout.read(65536)
                if not data:
                    break
                if self.flv_srv:
                    self.flv_srv.buffer.write(data)
        except Exception:
            pass

    def _start_push(self, kind):
        """RTMP / SRT 推流：从 TS 管道 -c copy 转封装推到目标。"""
        c = self.cfg
        ff = c["ffmpeg"]
        if kind == "rtmp":
            url = c.get("rtmp_url", "").strip()
            if not url:
                self.log("[RTMP] 未填推流地址，跳过")
                return
            cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-re", "-f", "mpegts",
                   "-analyzeduration", "2000000", "-probesize", "2000000", "-i", "pipe:0",
                   "-c", "copy", "-f", "flv", url]
            p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
            self.log("[RTMP] 推流 → " + url.split("?")[0])
        else:
            url = c.get("srt_url", "").strip()
            if not url:
                self.log("[SRT] 未填推流地址，跳过")
                return
            cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "mpegts",
                   "-analyzeduration", "2000000", "-probesize", "2000000", "-i", "pipe:0",
                   "-c", "copy", "-f", "mpegts", url]
            p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
            self.log("[SRT] 推流 → " + url)
        self.workers.append((kind, p))
        threading.Thread(target=self._pump_push_err, args=(kind, p), daemon=True).start()

    def _pump_push_err(self, kind, p):
        try:
            for line in p.stderr:
                s = line.decode("utf-8", "replace").strip()
                if s and any(k in s.lower() for k in ("error", "failed", "refused")):
                    self.log("[%s] %s" % (kind.upper(), s))
        except Exception:
            pass

    def _start_ndi(self):
        """NDI 发送：TS → ffmpeg 解码为 rawvideo bgrx / pcm → NDI SDK 发送。"""
        try:
            import ndi_bridge as N
        except Exception as e:
            self.log("[NDI] 模块加载失败: " + str(e))
            return
        if not N.load_dll():
            self.log("[NDI] 未找到 NDI Runtime，跳过（请安装 NDI 6 Tools）")
            return
        c = self.cfg
        w, h, fps = int(c["width"]), int(c["height"]), int(c["fps"])
        name = c.get("ndi_name", "AI-VOX3").strip() or "AI-VOX3"
        try:
            self.ndi_sender = N.NdiSender(name, w, h, fps=fps, on_log=self.log)
        except Exception as e:
            self.log("[NDI] 创建发送源失败: " + str(e))
            return
        ff = c["ffmpeg"]
        # 视频解码：TS → bgrx rawvideo
        vcmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "mpegts",
                "-analyzeduration", "2000000", "-probesize", "2000000", "-i", "pipe:0",
                "-an", "-vf", "scale=%d:%d" % (w, h), "-pix_fmt", "bgrx",
                "-f", "rawvideo", "pipe:1"]
        pv = subprocess.Popen(vcmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, bufsize=0, creationflags=CREATE_NO_WINDOW)
        self.workers.append(("ndi_v", pv))
        # 音频解码：TS → s16le 48000 stereo
        acmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "mpegts",
                "-analyzeduration", "2000000", "-probesize", "2000000", "-i", "pipe:0",
                "-vn", "-ar", "48000", "-ac", "2", "-f", "s16le", "pipe:1"]
        pa = subprocess.Popen(acmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, bufsize=0, creationflags=CREATE_NO_WINDOW)
        self.workers.append(("ndi_a", pa))
        threading.Thread(target=self._pump_ndi_video, args=(pv,), daemon=True).start()
        threading.Thread(target=self._pump_ndi_audio, args=(pa,), daemon=True).start()
        self.log("[NDI] 已发送源，OBS/vMix 可发现: " + name)

    def _pump_ndi_video(self, p):
        w, h = int(self.cfg["width"]), int(self.cfg["height"])
        frame_size = w * h * 4
        try:
            while not self.stop_evt.is_set():
                data = p.stdout.read(frame_size)
                if not data or len(data) < frame_size:
                    break
                if self.ndi_sender:
                    self.ndi_sender.feed_video(data, fourcc=7)  # FOURCC_BGRX
        except Exception as e:
            self.log("[NDI 视频] " + str(e))

    def _pump_ndi_audio(self, p):
        block = 48000 * 2 * 2 // 50  # 20ms = 1920 bytes
        try:
            while not self.stop_evt.is_set():
                data = p.stdout.read(block)
                if not data:
                    break
                if self.ndi_sender:
                    self.ndi_sender.feed_audio(data, sample_rate=48000, channels=2)
        except Exception as e:
            self.log("[NDI 音频] " + str(e))

    # ---------------------------------------------------------------- 主流程
    def start(self):
        self.stop_evt.clear()
        self._build_targets()
        cmd = self._encode_cmd()
        self.log("[编码] " + " ".join(os.path.basename(cmd[0]).split()).join(["", ""]) if False else
                 "[编码] H.264+AAC → TS 管道，一次编码多路分发")
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     bufsize=0, creationflags=CREATE_NO_WINDOW)
        threading.Thread(target=self._pump_stderr, daemon=True).start()
        self._start_dispatch()
        outs = self.cfg.get("outputs", [])
        if "hls" in outs:
            self._start_hls()
        if "flv" in outs:
            self._start_flv()
        for kind in ("rtmp", "srt"):
            if kind in outs:
                self._start_push(kind)
        if "ndi" in outs:
            self._start_ndi()
        if self.socks:
            self.log("[分发] " + ", ".join(
                ("组播" if mc else "单播") + " %s:%d" % (ip, pt)
                for (ip, pt, mc) in self.targets))
        return True

    def _pump_stderr(self):
        p = self.proc
        if not p:
            return
        try:
            for line in p.stderr:
                s = line.decode("utf-8", "replace").strip()
                if s:
                    self._last_err = s
                    if any(k in s.lower() for k in ("error", "invalid", "failed", "cannot")):
                        self.log("[ffmpeg] " + s)
        except Exception:
            pass

    def _start_dispatch(self):
        self.socks = self._make_sockets()
        proc = self.proc
        c = self.cfg
        outs = c.get("outputs", [])
        rec = None
        if "record" in outs:
            path = c.get("record_path") or os.path.join(os.environ.get("TEMP", "."), "aivox3_record.ts")
            try:
                rec = open(path, "wb")
                self.log("[录制] " + path)
            except Exception as e:
                self.log("[录制] 无法打开文件: " + str(e))
        self._rec = rec
        # 附加输出的 stdin 集合（HLS/FLV/RTMP/SRT/NDI 都要 TS 副本）
        sink_procs = [p for kind, p in self.workers if kind in ("hls", "flv", "rtmp", "srt", "ndi_v", "ndi_a")]
        self._sinks = sink_procs

        def dispatch():
            CHUNK = 188 * 7
            buf = bytearray()
            try:
                while not self.stop_evt.is_set():
                    data = proc.stdout.read(CHUNK - len(buf))
                    if not data:
                        break
                    buf.extend(data)
                    while len(buf) >= CHUNK:
                        pkt = bytes(buf[:CHUNK])
                        del buf[:CHUNK]
                        for s, addr in self.socks:
                            try:
                                s.sendto(pkt, addr)
                            except Exception:
                                pass
                        if rec:
                            try:
                                rec.write(pkt)
                            except Exception:
                                pass
                        for sp in self._sinks:
                            try:
                                sp.stdin.write(pkt)
                            except Exception:
                                pass
                        self.stats.add(len(pkt), len(self.socks))
                if buf:
                    for s, addr in self.socks:
                        try:
                            s.sendto(bytes(buf), addr)
                        except Exception:
                            pass
                    for sp in self._sinks:
                        try:
                            sp.stdin.write(bytes(buf))
                        except Exception:
                            pass
                    self.stats.add(len(buf), len(self.socks))
            except Exception as e:
                self.log("[分发错误] " + str(e))
            finally:
                for s, _ in self.socks:
                    try:
                        s.close()
                    except Exception:
                        pass
                if rec:
                    try:
                        rec.flush(); rec.close()
                    except Exception:
                        pass
                for sp in self._sinks:
                    try:
                        if sp.stdin:
                            sp.stdin.close()
                    except Exception:
                        pass
                self.log("[分发] 已停止")

        threading.Thread(target=dispatch, daemon=True).start()

    def stop(self):
        self.stop_evt.set()
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate(); self.proc.wait(timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        for kind, p in self.workers:
            try:
                if p.poll() is None:
                    p.terminate(); p.wait(timeout=2)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        self.workers = []
        if self.ndi_sender:
            self.ndi_sender.close(); self.ndi_sender = None
        if self.flv_srv:
            self.flv_srv.stop(); self.flv_srv = None
        if self.httpd:
            try:
                self.httpd.shutdown(); self.httpd.server_close()
            except Exception:
                pass
            self.httpd = None
        self.log("[系统] 已停止")

    def is_running(self):
        return self.proc is not None and self.proc.poll() is None


# ============================================================================= CLI
def run_cli(args):
    ff = find_ffmpeg()
    if not ff:
        print("[错误] 未找到 ffmpeg"); return 2
    if args.list_devices:
        print("ffmpeg:", ff)
        for kind, name in dshow_devices(ff):
            print("  [%s] %s" % (kind, name))
        try:
            import ndi_bridge as N
            print("NDI DLL:", N.find_ndi_dll(), "版本:", N.ndi_version())
            print("NDI 源:", N.discover_sources(1.5))
        except Exception as e:
            print("NDI 探测:", e)
        return 0
    outs = [x.strip() for x in args.out.split(",") if x.strip()]
    camera_url = ""
    if args.source == "camera" and args.ip:
        camera_url = camera_presets.build_url(
            brand=args.brand, ip=args.ip, user=args.user, pwd=args.pwd,
            port=args.rtsp_port, channel=args.channel, stream=args.stream)
    cfg = dict(
        ffmpeg=ff, source=args.source, outputs=outs, group=args.group, port=args.port,
        unicast=args.unicast, iface=args.iface or auto_iface_ip(), ttl=1,
        camera=args.camera, mic=args.mic, vdevice=args.vdevice,
        screen_mode=args.screen_mode, window_title=args.window_title,
        screen_region=args.screen_region, screen_audio=args.screen_audio,
        brand=args.brand, ip=args.ip, user=args.user, pwd=args.pwd,
        rtsp_port=args.rtsp_port, channel=args.channel, stream=args.stream,
        camera_url=camera_url, ndi_device=args.ndi_device, ndi_audio="",
        url=args.url, width=args.width, height=args.height, fps=args.fps,
        vbitrate=args.vbitrate, vcodec=args.vcodec, seconds=args.seconds,
        hls_port=args.hls_port, flv_port=args.flv_port,
        rtmp_url=args.rtmp_url, srt_url=args.srt_url, ndi_name=args.ndi_name,
        record_path=args.record, realtime=True,
    )
    print("[配置] 源=%s 输出=%s %dx%d@%d" % (cfg["source"], ",".join(outs),
          cfg["width"], cfg["height"], cfg["fps"]))
    gw = StreamGateway(cfg, on_log=lambda m: print(m))
    gw.start()
    try:
        while gw.is_running() and not (args.seconds > 0 and gw.stats.snapshot()["seconds"] > args.seconds + 3):
            time.sleep(0.5)
            st = gw.stats.snapshot()
            print("\r[状态] %.0fs %.2fMbps %.1fMB %d包" %
                  (st["seconds"], st["mbps"], st["mb"], st["packets"]), end="", flush=True)
    except KeyboardInterrupt:
        print("\n[中断]")
    finally:
        gw.stop()
    print("\n完成。")
    return 0


# ============================================================================= GUI
def run_gui():
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog
    ff = find_ffmpeg()
    root = tk.Tk()
    header, content = ui_theme.setup(root, APP_TITLE,
        "参照 SRS · 一路输入多协议桥接 · 摄像头/NDI/屏幕/采集卡/单播组播",
        "860x760", (800, 700))
    if not ff:
        messagebox.showwarning(APP_TITLE, "未找到 ffmpeg，请先安装或放到程序目录。")

    # ---------- ① 输入源 ----------
    f0 = ui_theme.card(content, "① 输入源（Ingest）")
    f0.pack(fill="x", pady=(0, 6))
    v_src = tk.StringVar(value="test")
    for i, (val, txt) in enumerate(INPUTS):
        ttk.Radiobutton(f0, text=txt, variable=v_src, value=val).grid(
            row=0, column=i % 3, columnspan=1, sticky="w", padx=(4, 8), pady=4)
    # 各行参数
    devs = []
    if ff:
        devs = dshow_devices(ff)
    cams = [n for k, n in devs if k == "video"]
    mics = [n for k, n in devs if k == "audio"]

    # 本机采集
    r_cap = tk.Frame(f0, bg=ui_theme.BG_CARD); r_cap.grid(row=1, column=0, columnspan=6, sticky="ew", padx=4, pady=2)
    v_dev = tk.StringVar(value="（无）"); v_cam = tk.StringVar(value="（无）"); v_mic = tk.StringVar(value="（无）")
    tk.Label(r_cap, text="采集卡/HDMI设备", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(4, 2))
    ttk.Combobox(r_cap, textvariable=v_dev, values=["（无）"] + cams, width=22, state="readonly").pack(side="left", padx=2)
    tk.Label(r_cap, text="或摄像头", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(8, 2))
    ttk.Combobox(r_cap, textvariable=v_cam, values=["（无）"] + cams, width=20, state="readonly").pack(side="left", padx=2)
    tk.Label(r_cap, text="麦克风", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(8, 2))
    ttk.Combobox(r_cap, textvariable=v_mic, values=["（无）"] + mics, width=20, state="readonly").pack(side="left", padx=2)

    # 屏幕
    r_scr = tk.Frame(f0, bg=ui_theme.BG_CARD); r_scr.grid(row=2, column=0, columnspan=6, sticky="ew", padx=4, pady=2)
    v_scrmode = tk.StringVar(value="desktop")
    for val, txt in [("desktop", "全屏"), ("window", "窗口"), ("region", "区域")]:
        ttk.Radiobutton(r_scr, text=txt, variable=v_scrmode, value=val).pack(side="left", padx=(4, 2))
    v_title = tk.StringVar(value=""); v_region = tk.StringVar(value="0,0,1280,720")
    tk.Label(r_scr, text="窗口标题", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(8, 2))
    ttk.Entry(r_scr, textvariable=v_title, width=16).pack(side="left", padx=2)
    tk.Label(r_scr, text="区域x,y,w,h", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(8, 2))
    ttk.Entry(r_scr, textvariable=v_region, width=16).pack(side="left", padx=2)
    tk.Label(r_scr, text="音频", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(8, 2))
    v_scraudio = tk.StringVar(value="none")
    ttk.Combobox(r_scr, textvariable=v_scraudio, values=["none"] + mics, width=18, state="readonly").pack(side="left", padx=2)

    # 摄像头
    r_cam = tk.Frame(f0, bg=ui_theme.BG_CARD); r_cam.grid(row=3, column=0, columnspan=6, sticky="ew", padx=4, pady=2)
    v_brand = tk.StringVar(value="hikvision")
    v_ip = tk.StringVar(value=""); v_user = tk.StringVar(value="admin"); v_pwd = tk.StringVar(value="")
    v_rtspport = tk.StringVar(value="554"); v_ch = tk.StringVar(value="1"); v_stream = tk.StringVar(value="main")
    v_useipc = tk.BooleanVar(value=False)
    tk.Label(r_cam, text="品牌", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(4, 2))
    cb_brand = ttk.Combobox(r_cam, textvariable=v_brand, values=list(camera_presets.PRESETS.keys()), width=12, state="readonly")
    cb_brand.pack(side="left", padx=2)
    for lab, var, w in [("IP", v_ip, 15), ("用户", v_user, 10), ("密码", v_pwd, 10),
                        ("RTSP端口", v_rtspport, 7), ("通道", v_ch, 5)]:
        tk.Label(r_cam, text=lab, bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(6, 2))
        ttk.Entry(r_cam, textvariable=var, width=w, show="*" if lab == "密码" else None).pack(side="left", padx=2)
    tk.Label(r_cam, text="码流", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(6, 2))
    ttk.Combobox(r_cam, textvariable=v_stream, values=["main", "sub"], width=6, state="readonly").pack(side="left", padx=2)
    ttk.Checkbutton(r_cam, text="IPC直连", variable=v_useipc).pack(side="left", padx=(6, 2))
    lbl_camurl = tk.Label(r_cam, text="", bg=ui_theme.BG_CARD, fg=ui_theme.CYAN, font=ui_theme.MONO_SM, anchor="w")
    lbl_camurl.pack(side="left", padx=(8, 2), fill="x", expand=True)

    # NDI / URL
    r_net = tk.Frame(f0, bg=ui_theme.BG_CARD); r_net.grid(row=4, column=0, columnspan=6, sticky="ew", padx=4, pady=2)
    v_ndidev = tk.StringVar(value="（无）")
    tk.Label(r_net, text="NDI源", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(4, 2))
    cb_ndi = ttk.Combobox(r_net, textvariable=v_ndidev, values=["（无）"], width=30, state="readonly")
    cb_ndi.pack(side="left", padx=2)
    def refresh_ndi():
        try:
            import ndi_bridge as N
            if not N.load_dll():
                messagebox.showinfo(APP_TITLE, "未检测到 NDI Runtime，请安装 NDI 6 Tools"); return
            srcs = N.discover_sources(2.0)
            cb_ndi.config(values=["（无）"] + srcs)
            if srcs:
                v_ndidev.set(srcs[0])
            lbl_hint2.config(text="发现 %d 个 NDI 源" % len(srcs))
        except Exception as e:
            messagebox.showerror(APP_TITLE, "NDI 发现失败: " + str(e))
    ttk.Button(r_net, text="刷新NDI源", command=refresh_ndi, width=10).pack(side="left", padx=2)
    v_url = tk.StringVar(value="rtmp://127.0.0.1/live/stream")
    tk.Label(r_net, text="拉流URL", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(10, 2))
    ttk.Entry(r_net, textvariable=v_url, width=40).pack(side="left", padx=2, fill="x", expand=True)

    # ---------- ② 输出 ----------
    f1 = ui_theme.card(content, "② 分发输出（Delivery）—— 一次编码，多协议桥接")
    f1.pack(fill="x", pady=(0, 6))
    v_out = {}
    for i, (key, txt) in enumerate(OUTPUTS):
        v_out[key] = tk.BooleanVar(value=(key in ("multicast", "flv")))
        ttk.Checkbutton(f1, text=txt, variable=v_out[key]).grid(row=0, column=i % 4, columnspan=1, sticky="w", padx=(4, 6), pady=3)
    g1 = tk.Frame(f1, bg=ui_theme.BG_CARD); g1.grid(row=1, column=0, columnspan=8, sticky="ew", padx=4, pady=2)
    v_group = tk.StringVar(value=DEFAULT_GROUP); v_port = tk.StringVar(value=str(DEFAULT_PORT))
    v_uni = tk.StringVar(value=DEFAULT_UNICAST); v_iface = tk.StringVar(value=auto_iface_ip())
    for lab, var, w in [("组播地址", v_group, 17), ("端口", v_port, 7),
                        ("单播目标(逗号分隔)", v_uni, 26), ("本机网卡IP", v_iface, 15)]:
        tk.Label(g1, text=lab, bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(6, 2))
        ttk.Entry(g1, textvariable=var, width=w).pack(side="left", padx=2)
    g2 = tk.Frame(f1, bg=ui_theme.BG_CARD); g2.grid(row=2, column=0, columnspan=8, sticky="ew", padx=4, pady=2)
    v_rtmp = tk.StringVar(value="rtmp://127.0.0.1/live/stream")
    v_srt = tk.StringVar(value="srt://127.0.0.1:9000?mode=caller")
    v_ndiname = tk.StringVar(value="AI-VOX3")
    v_hlsport = tk.StringVar(value=str(DEFAULT_HLS_PORT)); v_flvport = tk.StringVar(value=str(DEFAULT_FLV_PORT))
    for lab, var, w in [("RTMP目标", v_rtmp, 30), ("SRT目标", v_srt, 28), ("NDI源名", v_ndiname, 12),
                        ("HLS端口", v_hlsport, 7), ("FLV端口", v_flvport, 7)]:
        tk.Label(g2, text=lab, bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(6, 2))
        ttk.Entry(g2, textvariable=var, width=w).pack(side="left", padx=2)

    # ---------- ③ 编码 + 拉流地址 ----------
    f2 = ui_theme.card(content, "③ 编码参数 / 通用播放器拉流地址")
    f2.pack(fill="x", pady=(0, 6))
    g3 = tk.Frame(f2, bg=ui_theme.BG_CARD); g3.pack(fill="x", padx=4, pady=3)
    v_w = tk.StringVar(value="1280"); v_h = tk.StringVar(value="720"); v_fps = tk.StringVar(value="25")
    v_br = tk.StringVar(value="2000"); v_vcodec = tk.StringVar(value="libx264")
    for lab, var, w in [("宽", v_w, 6), ("高", v_h, 6), ("帧率", v_fps, 6), ("码率kbps", v_br, 8)]:
        tk.Label(g3, text=lab, bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(6, 2))
        ttk.Entry(g3, textvariable=var, width=w).pack(side="left", padx=2)
    tk.Label(g3, text="编码器", bg=ui_theme.BG_CARD, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(8, 2))
    ttk.Combobox(g3, textvariable=v_vcodec, values=["libx264", "h264_nvenc", "h264_qsv"], width=12, state="readonly").pack(side="left", padx=2)
    g4 = tk.Frame(f2, bg=ui_theme.BG_CARD); g4.pack(fill="x", padx=4, pady=3)
    v_rec = tk.BooleanVar(value=False); v_recpath = tk.StringVar(value=os.path.join(os.environ.get("TEMP", "."), "aivox3_record.ts"))
    ttk.Checkbutton(g4, text="本地录制", variable=v_rec).pack(side="left", padx=(6, 4))
    ttk.Entry(g4, textvariable=v_recpath, width=44).pack(side="left", padx=2)
    ttk.Button(g4, text="浏览…", width=8, command=lambda: v_recpath.set(
        filedialog.asksaveasfilename(defaultextension=".ts", initialfile="aivox3_record.ts") or v_recpath.get())).pack(side="left", padx=2)
    lbl_addr = tk.Label(f2, text="播放器地址：勾选输出后自动生成",
        bg=ui_theme.BG_CARD, fg=ui_theme.GREEN, font=ui_theme.MONO_SM, anchor="w", justify="left")
    lbl_addr.pack(fill="x", padx=6, pady=3)

    # ---------- 控制 ----------
    f3 = tk.Frame(content, bg=ui_theme.BG); f3.pack(fill="x", pady=(2, 4))
    btn_start = ttk.Button(f3, text="▶ 启动网关", style="Accent.TButton")
    btn_start.pack(side="left", padx=(4, 6))
    btn_stop = ttk.Button(f3, text="■ 停止", state="disabled"); btn_stop.pack(side="left", padx=4)
    v_seconds = tk.StringVar(value="0")
    tk.Label(f3, text="时长(秒,0=持续)", bg=ui_theme.BG, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT).pack(side="left", padx=(16, 2))
    ttk.Entry(f3, textvariable=v_seconds, width=7).pack(side="left", padx=2)
    lbl_hint2 = tk.Label(f3, text="就绪", bg=ui_theme.BG, fg=ui_theme.FG_MUTED, font=ui_theme.UI_FONT)
    lbl_hint2.pack(side="left", padx=10)

    f4 = ui_theme.card(content, "运行日志 / 实时状态")
    f4.pack(fill="both", expand=True)
    txt_log = ui_theme.stat_text(f4, height=8); txt_log.pack(fill="both", expand=True, padx=2, pady=2)

    gw = [None]
    def log(msg):
        try:
            txt_log.insert("end", msg + "\n"); txt_log.see("end")
        except Exception:
            pass

    def update_camurl(*_):
        try:
            u = camera_presets.build_url(
                brand=v_brand.get(), ip=v_ip.get() or "<IP>", user=v_user.get(), pwd=v_pwd.get(),
                port=int(v_rtspport.get() or 554), channel=int(v_ch.get() or 1), stream=v_stream.get(),
                use_ipc=v_useipc.get())
            lbl_camurl.config(text=u.replace(v_pwd.get(), "***" if v_pwd.get() else ""))
        except Exception:
            pass
    for var in (v_brand, v_ip, v_user, v_pwd, v_rtspport, v_ch, v_stream, v_useipc):
        var.trace_add("write", update_camurl)
    update_camurl()

    def update_addr(*_):
        ip = auto_iface_ip()
        lines = []
        if v_out["multicast"].get():
            lines.append("VLC/ffplay 组播: udp://@%s:%s   (ffplay -i udp://%s:%s)" %
                         (v_group.get(), v_port.get(), v_group.get(), v_port.get()))
        if v_out["unicast"].get():
            for spec in v_uni.get().split(","):
                spec = spec.strip()
                if not spec: continue
                ipu = spec.rsplit(":", 1)[0] if ":" in spec else spec
                lines.append("单播(接收端绑定 %s): udp://@%s" % (spec, ipu))
        if v_out["hls"].get():
            lines.append("HLS: http://%s:%s/live.m3u8" % (ip, v_hlsport.get()))
        if v_out["flv"].get():
            lines.append("HTTP-FLV: http://%s:%s/live.flv" % (ip, v_flvport.get()))
        if v_out["rtmp"].get():
            lines.append("RTMP 推流 → %s" % v_rtmp.get())
        if v_out["srt"].get():
            lines.append("SRT 推流 → %s" % v_srt.get())
        if v_out["ndi"].get():
            lines.append("NDI 源名(供OBS/vMix发现): %s" % v_ndiname.get())
        if v_out["record"].get():
            lines.append("录制 → %s" % v_recpath.get())
        lbl_addr.config(text="播放器地址：\n" + ("\n".join(lines) if lines else "（未勾选任何输出）"))
    for var in list(v_out.values()) + [v_group, v_port, v_uni, v_hlsport, v_flvport, v_rtmp, v_srt, v_ndiname, v_recpath]:
        var.trace_add("write", update_addr)
    update_addr()

    def sync_source(*_):
        src = v_src.get()
        r_cap.grid_configure(sticky="ew") if src == "capture" else None
        # 通过禁用无关输入控件来提示（简化：仅着色提示）
        colors = {"capture": ui_theme.GREEN, "screen": ui_theme.GREEN,
                  "camera": ui_theme.GREEN, "ndi": ui_theme.GREEN, "url": ui_theme.GREEN}
        lbl_hint2.config(text="当前输入: " + dict(INPUTS)[src] if src != "test" else "当前输入: 内置测试流",
                         fg=colors.get(src, ui_theme.CYAN))
    v_src.trace_add("write", sync_source)
    sync_source()

    def on_start():
        if not ff:
            messagebox.showerror(APP_TITLE, "未找到 ffmpeg"); return
        outs = [k for k, var in v_out.items() if var.get()]
        if not outs:
            messagebox.showinfo(APP_TITLE, "请至少勾选一个输出"); return
        cfg = dict(
            ffmpeg=ff, source=v_src.get(), outputs=outs,
            group=v_group.get().strip(), port=int(v_port.get() or 6000),
            unicast=v_uni.get().strip(), iface=v_iface.get().strip() or auto_iface_ip(), ttl=1,
            camera=v_cam.get(), mic=v_mic.get(), vdevice=v_dev.get(),
            screen_mode=v_scrmode.get(), window_title=v_title.get(), screen_region=v_region.get(),
            screen_audio=v_scraudio.get(),
            brand=v_brand.get(), ip=v_ip.get(), user=v_user.get(), pwd=v_pwd.get(),
            rtsp_port=int(v_rtspport.get() or 554),
            channel=int(v_ch.get() or 1), stream=v_stream.get(), use_ipc=v_useipc.get(),
            camera_url="", ndi_device=v_ndidev.get(), ndi_audio="",
            url=v_url.get().strip(), width=int(v_w.get() or 1280), height=int(v_h.get() or 720),
            fps=int(v_fps.get() or 25), vbitrate=int(v_br.get() or 2000), vcodec=v_vcodec.get(),
            seconds=int(v_seconds.get() or 0), hls_port=int(v_hlsport.get() or 8088),
            flv_port=int(v_flvport.get() or 8091), rtmp_url=v_rtmp.get().strip(),
            srt_url=v_srt.get().strip(), ndi_name=v_ndiname.get().strip(),
            record_path=v_recpath.get().strip() if v_rec.get() else "", realtime=True,
        )
        s = StreamGateway(cfg, on_log=log)
        try:
            s.start()
        except Exception as e:
            messagebox.showerror(APP_TITLE, "启动失败: " + str(e)); return
        gw[0] = s
        ui_theme.set_lamp(header, ui_theme.GREEN)
        btn_start.config(state="disabled"); btn_stop.config(state="normal")
        lbl_hint2.config(text="运行中…", fg=ui_theme.GREEN)
        log("[系统] 网关已启动，输出: " + ",".join(outs))

    def on_stop():
        if gw[0]:
            gw[0].stop(); gw[0] = None
        ui_theme.set_lamp(header, ui_theme.FG_MUTED)
        btn_start.config(state="normal"); btn_stop.config(state="disabled")
        lbl_hint2.config(text="已停止", fg=ui_theme.FG_MUTED)

    btn_start.config(command=on_start); btn_stop.config(command=on_stop)

    def tick():
        s = gw[0]
        if s and s.is_running():
            st = s.stats.snapshot()
            lbl_hint2.config(text="%.0fs %.2fMbps %.1fMB %d包" %
                             (st["seconds"], st["mbps"], st["mb"], st["packets"]), fg=ui_theme.GREEN)
            root.after(500, tick)
        elif s and s.proc and s.proc.poll() is not None:
            log("[系统] 编码进程结束 rc=%s" % s.proc.poll())
            on_stop(); root.after(500, tick)
        else:
            root.after(500, tick)
    root.after(500, tick)

    root.protocol("WM_DELETE_WINDOW", lambda: (on_stop() if gw[0] else None, root.destroy()))
    root.mainloop()


def build_parser():
    ap = argparse.ArgumentParser(description="AI-VOX3 多协议流媒体网关 v4（参照 SRS）")
    ap.add_argument("--source", choices=[x[0] for x in INPUTS], default="test")
    ap.add_argument("--out", default="multicast", help="输出逗号分隔: multicast,unicast,hls,flv,rtmp,srt,ndi,record 或 both")
    ap.add_argument("--group", default=DEFAULT_GROUP)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="UDP组播端口")
    ap.add_argument("--unicast", default=DEFAULT_UNICAST)
    ap.add_argument("--iface", default="")
    ap.add_argument("--camera", default=""); ap.add_argument("--mic", default="")
    ap.add_argument("--vdevice", default="", help="采集卡/HDMI dshow 设备名")
    ap.add_argument("--screen-mode", choices=["desktop", "window", "region"], default="desktop")
    ap.add_argument("--window-title", default=""); ap.add_argument("--screen-region", default="0,0,1280,720")
    ap.add_argument("--screen-audio", default="none")
    ap.add_argument("--brand", default="hikvision"); ap.add_argument("--ip", default="")
    ap.add_argument("--user", default="admin"); ap.add_argument("--pwd", default="")
    ap.add_argument("--rtsp-port", type=int, default=None); ap.add_argument("--channel", type=int, default=1)
    ap.add_argument("--stream", choices=["main", "sub"], default="main")
    ap.add_argument("--ndi-device", default=""); ap.add_argument("--url", default="")
    ap.add_argument("--width", type=int, default=1280); ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--fps", type=int, default=25); ap.add_argument("--vbitrate", type=int, default=2000)
    ap.add_argument("--vcodec", default="libx264")
    ap.add_argument("--seconds", type=int, default=0)
    ap.add_argument("--hls-port", type=int, default=DEFAULT_HLS_PORT)
    ap.add_argument("--flv-port", type=int, default=DEFAULT_FLV_PORT)
    ap.add_argument("--rtmp-url", default=""); ap.add_argument("--srt-url", default="")
    ap.add_argument("--ndi-name", default="AI-VOX3"); ap.add_argument("--record", default="")
    ap.add_argument("--list-devices", action="store_true"); ap.add_argument("--nogui", action="store_true")
    return ap


def main():
    args = build_parser().parse_args()
    if args.nogui or args.list_devices or args.seconds > 0 or args.source != "test":
        return run_cli(args)
    run_gui()
    return 0


if __name__ == "__main__":
    sys.exit(main())
