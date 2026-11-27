#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
zlm_server.py —— 单一服务器 · 多通道组播单播流媒体引擎

架构参照 ZLMediaKit + SRS：
  · 单一服务器进程：一个 MediaServer，统一 HTTP 端口承载 REST API + 全部 HTTP 拉流
  · 流注册表：以 app/stream 统一编址（ZLM 的 MediaSource 概念）
  · 一次编码多协议桥接：每通道编码一次 H.264+AAC → TS 总线 → 多协议扇出（SRS 的转发模型）
  · REST API 控制面：/index/api/*（ZLM 接口名与返回格式）
  · WebHook 事件：on_publish/on_play/on_stream_changed/on_stream_none_reader/on_flow_report
  · GOP 缓存：新订阅者先收到最近 GOP，秒开

对外拉流（统一 http_port，如 8080）：
  HTTP-FLV   http://IP:8080/live/<stream>.flv
  WS-FLV     ws://IP:8080/live/<stream>.flv
  HTTP-TS    http://IP:8080/live/<stream>.ts
  HLS        http://IP:8080/live/<stream>/index.m3u8
  UDP 组播   udp://@<group>:<port>   UDP 单播  udp://<ip>:<port>
  RTMP/SRT   推流输出；NDI 发送可被 OBS/vMix 发现

纯标准库 + 复用 camera_presets / ndi_bridge / find_ffmpeg。
"""
import os
import sys
import io
import json
import time
import threading
import queue
import socket
import struct
import subprocess
import http.server
import urllib.parse
from collections import OrderedDict

# v10.3：find_ffplay / app_dirs 一并转出，供 console_lite 统一走同一套探测逻辑
from av_server import find_ffmpeg, find_ffplay, app_dirs, auto_iface_ip
import camera_presets
import formats as FMT
import profiles
from sources import SourcePool
from route_matrix import RouteMatrix
from cache_manager import CacheManager, default_tester_dir
import lan_discovery as LD
try:
    import screen_capture as SC          # v8.8：多屏/窗口枚举（桌面+WEB 共用）
except Exception:
    SC = None

try:
    CREATE_NO_WINDOW = 0x08000000
except Exception:
    CREATE_NO_WINDOW = 0


def find_ffprobe():
    """ffprobe 通常与 ffmpeg 同目录；找不到再回退 PATH。返回绝对路径或空串。"""
    try:
        ff = find_ffmpeg()
        if ff:
            cand = os.path.join(os.path.dirname(str(ff)),
                                "ffprobe.exe" if os.name == "nt" else "ffprobe")
            if os.path.isfile(cand):
                return cand
    except Exception:
        pass
    for name in (("ffprobe.exe", "ffprobe") if os.name == "nt" else ("ffprobe",)):
        found = None
        try:
            found = subprocess.run(["where" if os.name == "nt" else "which", name],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   creationflags=CREATE_NO_WINDOW).stdout.decode(
                                       "utf-8", "replace").strip().splitlines()
        except Exception:
            pass
        if found:
            return found[0].strip()
    return ""


def _probe_audio_by_ffmpeg(url, timeout=6.0):
    """没有 ffprobe 时的回退探测：用 ffmpeg 自身读流头，从 stderr 里找 Audio 流。

    换机安装只带 ffmpeg.exe（ffprobe 单文件 200MB+，没必要塞进安装包），
    缺 ffprobe 时若直接返回 False，带音轨的 URL 源会被误判成无声而静音。
    """
    ff = find_ffmpeg()
    if not ff:
        return False
    usec = int(timeout * 1000000)
    cmd = [ff, "-hide_banner", "-rw_timeout", str(usec), "-i", str(url),
           "-t", "0", "-f", "null", "-"]
    try:
        p = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           timeout=timeout + 2, creationflags=CREATE_NO_WINDOW)
        txt = (p.stderr or b"").decode("utf-8", "replace")
        return "Audio:" in txt
    except Exception:
        return False


def probe_has_audio(url, timeout=6.0):
    """探测网络拉流 URL 是否自带音轨。

    返回 True=有音轨（应直接透传源音频）/ False=无音轨或探测失败（改用备选音源）。
    安全降级：ffprobe/ffmpeg 缺失、URL 非法、探测超时一律返回 False，
    绝不抛异常、不阻断启动。
    用 -rw_timeout(微秒) + 外层 subprocess timeout 双保险，避免卡死通道启动。
    """
    if not url or "://" not in str(url):
        return False
    fp = find_ffprobe()
    if not fp:
        return _probe_audio_by_ffmpeg(url, timeout)
    usec = int(timeout * 1000000)
    cmd = [fp, "-v", "error", "-select_streams", "a:0", "-show_entries",
           "stream=index,codec_name", "-of", "csv=p=0",
           "-rw_timeout", str(usec), "-analyzeduration", str(usec),
           "-probesize", "2000000", str(url)]
    # 源刚启动时首个分片可能还没生成，短重试 2 次（间隔 0.6s），
    # 避免"源稍后就绪却因首次探测失败被锁成静音"的时序误判。
    for attempt in range(2):
        try:
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               timeout=timeout + 2, creationflags=CREATE_NO_WINDOW)
            out = (p.stdout or b"").decode("utf-8", "replace").strip()
            if p.returncode == 0 and out:
                return True
        except Exception:
            pass
        if attempt == 0:
            time.sleep(0.6)
    return False

VERSION = "10.3.0"
CHUNK = 188 * 7          # 1316 bytes = 7 个 TS 包
GOP_CACHE_MAX = 2 * 1024 * 1024   # 2MB GOP 缓存（约 2 秒 @8Mbps），保证秒开
FLV_RING_MAX = 4 * 1024 * 1024

# ---- v12 多流稳定性参数（单一事实来源，集中在此便于调优）----
SUB_QUEUE_MAX = 4096      # 每订阅者队列容量（包）；多发突发时吸收抖动，减少丢包
SUB_DROP_BATCH = 512      # 慢消费者队列满时一次丢弃的旧包数（批量丢而非逐包丢）
GOP_TRIM_STEP = 256 * 1024   # GOP 缓存批量裁剪步长，避免每包 O(n) 头部搬移
FLV_TRIM_STEP = 256 * 1024   # FLV 环形缓冲批量裁剪步长
SINK_BATCH_PKTS = 64      # 转封装 sink 一次写入的 TS 包数，减少 write/flush 系统调用
SNAP_MAX_PARALLEL = 3     # 抓帧预览最大并发（每帧一个 ffmpeg 进程，需限流防进程风暴）
SNAP_CACHE_TTL = 1.5      # 抓帧缓存秒数：≥ 前端刷新间隔时，同格/多格共用一张图

# 抓帧并发闸门：矩阵多格/WEB 连续取帧时，每帧都会 subprocess 起一个 ffmpeg。
# 不设限会让 N 路预览同时创建 N 个解码进程，与编码进程抢 CPU 造成全局卡顿。
# 用非阻塞 acquire，抢不到就直接等别人的结果（单飞），不再重复起进程。
_SNAP_GATE = threading.Semaphore(SNAP_MAX_PARALLEL)

# ---- v10.2 抓帧缓存（单飞）----
# 现状：桌面矩阵、WEB 矩阵、通用播放器常同时预览同几路通道，旧实现每格每帧
# 都起一个 ffmpeg 去拉 HTTP-TS，一路 1 秒就能拉起 5~10 个进程。缓存 + 单飞后
# 同通道同尺寸在 TTL 内只解码一次，其余请求直接拿缓存，进程数下降一个数量级。
_snap_lock = threading.Lock()
_snap_cache = {}       # (key, w, h) -> (ts, png_bytes)
_snap_inflight = {}    # (key, w, h) -> threading.Event
_snap_err = {}         # (key, w, h) -> (ts, msg) 记录同批请求的失败原因，供等待者复用

# ---- v10.2 进程治理 ----
# FLV/HLS 是否常驻：默认 False（首次拉流按需启动），需要常驻可在通道配置
# 里设 eager_transcode=true。8 路输出全开 + 多通道时，常驻转封装是卡顿主因。
EAGER_TRANSCODE = False

# ffmpeg 子进程账本：所有由本程序创建的 ffmpeg 都登记，用于统计面板显示
# 与「进程数异常」快速定位。poll() 顺带回收已退出的进程，避免僵尸堆积。
_proc_lock = threading.Lock()
_proc_list = []


def track_proc(p):
    with _proc_lock:
        _proc_list.append(p)
        if len(_proc_list) > 128:      # 账本自清：只保留仍存活的
            _proc_list[:] = [q for q in _proc_list if q.poll() is None]
    return p


def ffmpeg_proc_count():
    """当前存活的 ffmpeg 子进程数（编码 + 转封装 + NDI 解码）。"""
    with _proc_lock:
        alive = [p for p in _proc_list if p.poll() is None]
        _proc_list[:] = alive
        return len(alive)


_NDI_CHECKED = None


def ndi_available():
    """NDI Runtime 可用性只探测一次并缓存，避免每个通道启动都加载 DLL、
    每次都打一条「未找到 Runtime」日志。"""
    global _NDI_CHECKED
    if _NDI_CHECKED is None:
        try:
            import ndi_bridge as N
            _NDI_CHECKED = bool(N.load_dll())
        except Exception:
            _NDI_CHECKED = False
    return _NDI_CHECKED


def snap_cache_stats():
    """供统计面板显示：缓存条目数、进行中的抓帧数。"""
    with _snap_lock:
        return {"entries": len(_snap_cache), "inflight": len(_snap_inflight)}


def snap_cache_clear(key=None):
    """切换通道 / 停止通道时清缓存，避免返回上一次的旧画面。"""
    with _snap_lock:
        if key is None:
            _snap_cache.clear()
        else:
            for k in [k for k in _snap_cache if k[0] == key]:
                _snap_cache.pop(k, None)



def _now():
    return int(time.time())


def _fallback_format_matrix():
    """getFormatMatrix 兜底：formats.py 尚未提供 format_matrix() 时，
    用 v6 输入/输出清单拼一个 6×8 结构，保证接口永远返回 code 0。"""
    inputs = [{"id": f["id"], "name": f["name"], "syntax": f.get("syntax", "")}
              for f in FMT.INPUT_FORMATS]
    outs, seen = [], set()
    for f in list(FMT.PULL_FORMATS) + list(FMT.PUSH_FORMATS):
        if f["id"] in seen:
            continue
        seen.add(f["id"])
        outs.append({"id": f["id"], "name": f["name"]})
        if len(outs) >= 8:
            break
    cells = [{"in": i["id"], "out": o["id"], "support": "transcode",
              "note": "统一编码为 H.264+AAC 后转封装输出（v7 兜底矩阵）"}
             for i in inputs for o in outs]
    return {"inputs": inputs, "outputs": outs, "cells": cells}


# ============================================================================ TS 总线
class TsBus:
    """一路编码的 TS 字节总线：一个生产者（编码进程），多个协议消费者订阅。
    新订阅者先收到 GOP 缓存实现秒开。

    多流稳定性：把「持锁做所有事」拆成两阶段——
      1) 锁内只更新 GOP/计数并复制订阅者快照，尽快释放锁；
      2) 锁外逐个入队，避免一个慢消费者阻塞其他所有协议出口。
    队列满时批量丢弃旧包（保留足够 GOP 供重新同步），并统计丢包供观测。
    """
    def __init__(self):
        self.gop = bytearray()
        self.subscribers = []          # list[queue.Queue]
        self.total = 0
        self.lock = threading.Lock()
        self.closed = False
        self.drop_pkts = 0             # 慢消费者丢弃包计数（多流卡顿可观测）
        self.drop_events = 0           # 发生丢弃的次数

    def subscribe(self, with_gop=True):
        q = queue.Queue(maxsize=SUB_QUEUE_MAX)
        with self.lock:
            if with_gop and self.gop:
                try:
                    q.put_nowait(bytes(self.gop))
                except Exception:
                    pass
            self.subscribers.append(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self.subscribers:
                self.subscribers.remove(q)

    def write(self, pkt):
        if not pkt:
            return
        # 阶段1：锁内只做共享状态更新 + 订阅者快照，缩短临界区。
        with self.lock:
            self.gop.extend(pkt)
            if len(self.gop) > GOP_CACHE_MAX + GOP_TRIM_STEP:
                # 批量裁剪，避免每包都 del 头部造成 O(n) 内存搬移（多流下开销放大）
                del self.gop[:GOP_TRIM_STEP]
            self.total += len(pkt)
            subs = tuple(self.subscribers)   # 快照：入队放到锁外
        # 阶段2：锁外入队。慢消费者只影响自己，不再把编码分发线程钉在锁里。
        for q in subs:
            try:
                q.put_nowait(pkt)
            except queue.Full:
                # 批量丢弃最旧的 SUB_DROP_BATCH 个包，一次性腾出空间；
                # 逐包 get+put 在高码率多流下会形成高频系统调用/锁竞争。
                dropped = 0
                for _ in range(SUB_DROP_BATCH):
                    try:
                        q.get_nowait()
                        dropped += 1
                    except Exception:
                        break
                try:
                    q.put_nowait(pkt)
                except Exception:
                    pass
                with self.lock:
                    self.drop_pkts += dropped
                    self.drop_events += 1

    def health(self):
        """返回总线健康度快照，供统计/API 观测慢消费者丢包。"""
        with self.lock:
            return {"drop_pkts": self.drop_pkts, "drop_events": self.drop_events,
                    "subscribers": len(self.subscribers), "total": self.total}

    def close(self):
        with self.lock:
            self.closed = True
            subs = tuple(self.subscribers)
        for q in subs:
            try:
                q.put_nowait(None)
            except Exception:
                pass


def _flv_prefix(data):
    """解析 FLV 开头的 tag 序列，提取完整握手前缀。

    FLV 结构：9B 文件头 + 4B PreviousTagSize0 + N 个 tag，
    每个 tag = 11B 头 + DataSize 数据 + 4B PreviousTagSize。

    返回 (prefix, complete)：
      prefix   = 文件头 + onMetaData(script) + AVC/AAC sequence header(含 SPS/PPS)；
      complete = 是否已遇到第一个普通媒体帧（即头部 tag 全部收齐）。

    为什么必须含 SPS/PPS：H.264 的解码参数在 FLV 里由 AVC sequence header
    (AVCPacketType=0) 携带，而非像 TS 那样每个关键帧带内重复。只发文件头、
    不发 sequence header，播放器会报 "Video: h264, none / unspecified size"。
    这段前缀脱离滚动缓冲永久保存，新客户端任意时刻接入都能初始化解码器。
    """
    empty = (b"", False)
    if not data or data[:3] != b"FLV" or len(data) < 13:
        return empty
    if data[9:13] != b"\x00\x00\x00\x00":
        return empty
    prefix = bytearray(data[:13])
    off = 13
    while off + 11 <= len(data):
        ttype = data[off]
        dsize = (data[off + 1] << 16) | (data[off + 2] << 8) | data[off + 3]
        tag_end = off + 11 + dsize
        prev_end = tag_end + 4
        if dsize > (1 << 24) or prev_end > len(data):
            break                                   # 数据不完整，等下一次累积
        tag_data = data[off + 11:tag_end]
        is_header = False
        if ttype == 18:                              # script tag: onMetaData
            is_header = True
        elif ttype == 9 and len(tag_data) >= 2 and (tag_data[0] & 0x0F) == 7 and tag_data[1] == 0:
            is_header = True                         # AVC sequence header (SPS/PPS)
        elif ttype == 8 and len(tag_data) >= 2 and (tag_data[0] >> 4) == 10 and tag_data[1] == 0:
            is_header = True                         # AAC sequence header
        if not is_header:
            return bytes(prefix), True               # 遇到首个媒体帧 → 头部收齐
        prefix.extend(data[off:prev_end])
        off = prev_end
    return bytes(prefix), False


class _FlvReader:
    def __init__(self, ring):
        self.ring = ring
        with ring.cv:
            self.pos = ring.total - len(ring.buf)   # 从缓存头部读，含关键帧，秒开
            # 握手前缀：每个新客户端都必须先收到 FLV 文件头，否则无法解码
            self.prefix = ring.header
        self.alive = True
        self._prefix_sent = False

    def read(self, timeout=5.0):
        ring = self.ring
        if not self._prefix_sent:
            self._prefix_sent = True
            if self.prefix:
                return self.prefix
        deadline = time.time() + timeout
        with ring.cv:
            # ring 关闭时立即返回 EOF，不再空等满 timeout（通道停止可快速断开读者）。
            while self.alive and not getattr(ring, "closed", False):
                if self.pos < ring.total:
                    oldest = ring.total - len(ring.buf)
                    if self.pos < oldest:
                        self.pos = oldest
                    off = self.pos - oldest
                    data = bytes(ring.buf[off:])
                    self.pos = ring.total
                    return data
                remain = deadline - time.time()
                if remain <= 0:
                    return b""
                ring.cv.wait(min(remain, 0.5))
            return b""


class FlvRing:
    """HTTP-FLV 共享缓冲：TS→FLV 转封装进程写入，多个 HTTP 客户端订阅。"""
    def __init__(self, max_size=FLV_RING_MAX):
        self.buf = bytearray()
        self.total = 0
        self.max = max_size
        self.cv = threading.Condition()
        self.clients = 0
        self.closed = False    # close() 后置位，读者可立即退出而不是等满超时
        self.header = b""      # 握手前缀(文件头+SPS/PPS)，脱离滚动缓冲永久保存
        self._hdr_scan = bytearray()   # 未收齐时累积首次输出，最多扫 1MB

    def write(self, data):
        if not data:
            return
        with self.cv:
            # 捕获握手前缀：ffmpeg 首次输出常跨多次 pipe 读，需累积到首个媒体帧
            if not self.header and len(self._hdr_scan) < (1 << 20):
                self._hdr_scan.extend(data)
                hp, complete = _flv_prefix(bytes(self._hdr_scan))
                if complete and hp:
                    self.header = hp
                    self._hdr_scan = bytearray()       # 收齐即释放
            self.buf.extend(data)
            self.total += len(data)
            if len(self.buf) > self.max + FLV_TRIM_STEP:
                # 批量裁剪：每 65536B 读都 del 头部是 O(n) 搬移，多客户端时放大卡顿
                del self.buf[:FLV_TRIM_STEP]
            self.cv.notify_all()

    def reader(self):
        return _FlvReader(self)

    def close(self):
        with self.cv:
            # 原实现写成 `alive = False if hasattr(alive) else True`，首次调用因
            # 未定义 alive 反而置 True，且读者并不看该字段 → close 完全失效。
            # 改为明确的 closed 标志并唤醒所有阻塞读者立即退出。
            self.closed = True
            self.cv.notify_all()


# ============================================================================ 流注册表
class StreamSource:
    """注册表中的一条流（ZLM 的 MediaSource）。"""
    def __init__(self, app, stream, channel):
        self.app = app
        self.stream = stream
        self.channel = channel
        self.create_stamp = _now()
        self.flv_ring = None
        self.hls_dir = ""

    @property
    def key(self):
        return "%s/%s" % (self.app, self.stream)

    def info(self, server_ip="127.0.0.1"):
        ch = self.channel
        st = ch.stats()
        src = ch.cfg.get("source", "test")
        origin = {"test": 0, "capture": 7, "screen": 7, "camera": 4,
                  "ndi": 4, "url": 4, "rtp": 3}.get(src, 0)
        origin_str = {"test": "test_stream", "capture": "device_chn", "screen": "device_chn",
                      "camera": "ffmpeg_pull", "ndi": "ffmpeg_pull", "url": "pull",
                      "rtp": "rtp_push"}.get(src, "unknown")
        fps = int(ch.cfg.get("fps", 25) or 25)
        w = int(ch.cfg.get("width", 1280) or 1280)
        h = int(ch.cfg.get("height", 720) or 720)
        readers = self.http_readers()
        tracks = [
            {"codec_type": 0, "codec_id": 0, "codec_id_name": "CodecH264",
             "ready": True, "fps": fps, "width": w, "height": h,
             "frames": st.get("packets", 0)},
            {"codec_type": 1, "codec_id": 2, "codec_id_name": "CodecAAC",
             "ready": True, "sample_bit": 16, "sample_rate": 48000,
             "channels": 2, "frames": st.get("packets", 0)},
        ]
        return {
            "app": self.app, "stream": self.stream, "schema": "h264+aac",
            "originType": origin, "originTypeStr": origin_str,
            "originUrl": ch.origin_url(), "createStamp": self.create_stamp,
            "aliveSecond": max(0, _now() - self.create_stamp) if ch.is_running() else 0,
            "bytesSpeed": int(st.get("mbps", 0) * 1024 * 1024 / 8),
            "readerCount": readers, "totalReaderCount": readers,
            "isRecording": ch.has_sink("record"),
            "tracks": tracks, "running": ch.is_running(),
        }

    def http_readers(self):
        if self.flv_ring:
            return self.flv_ring.clients
        return 0

    def urls(self, ip=None):
        ip = ip or auto_iface_ip() or "127.0.0.1"
        c = self.channel.cfg
        port = self.channel.server.http_port
        base = "live/%s" % self.stream
        outs = c.get("outputs", []) or []
        u = OrderedDict()
        # TS 总线是所有输出的基础：只要通道在跑就能拉到 MPEG-TS，无预热、最通用，
        # 始终放第一位作为 VLC / ffplay 等通用播放器的推荐地址。
        u["http-ts"] = "http://%s:%d/%s.ts" % (ip, port, base)
        # v8.8：FLV / HLS 均改为「按需懒启动」——首次拉流时服务端自动拉起对应
        # 转封装进程，不必事先在输出里勾选。因此三种 HTTP 协议始终全部列出，
        # 避免旧版「只推荐 http-flv 但它 404」的问题，也不再藏地址。
        u["http-flv"] = "http://%s:%d/%s.flv" % (ip, port, base)
        u["ws-flv"] = "ws://%s:%d/%s.flv" % (ip, port, base)
        u["hls"] = "http://%s:%d/%s/index.m3u8" % (ip, port, base)
        if "multicast" in outs or "both" in outs:
            u["multicast"] = "udp://@%s:%d" % (c.get("group", "239.255.43.100"), int(c.get("port", 6001)))
        if "unicast" in outs or "both" in outs:
            u["unicast"] = "udp://%s" % (c.get("unicast", "127.0.0.1:6002").split(",")[0].strip())
        if c.get("rtmp_url"):
            u["rtmp-push"] = c["rtmp_url"]
        if c.get("srt_url"):
            u["srt-push"] = c["srt_url"]
        if "ndi" in c.get("outputs", []):
            u["ndi"] = c.get("ndi_name", "AI-VOX3")
        return u

    def address_book(self, ip=None):
        """v6：完整推流/取流格式清单（WEB 与软件端共用）。"""
        ip = ip or self.channel.server.http_ip()
        port = self.channel.server.http_port
        return FMT.describe_channel(self.channel.cfg, ip, port)


class StreamRegistry:
    """app/stream → StreamSource 注册表。"""
    def __init__(self):
        self._m = OrderedDict()
        self.lock = threading.RLock()

    def add(self, source):
        with self.lock:
            self._m[source.key] = source
        return source

    def get(self, app, stream):
        with self.lock:
            return self._m.get("%s/%s" % (app, stream))

    def get_by_key(self, key):
        with self.lock:
            return self._m.get(key)

    def remove(self, app, stream):
        with self.lock:
            return self._m.pop("%s/%s" % (app, stream), None)

    def values(self):
        with self.lock:
            return list(self._m.values())

    def count(self):
        with self.lock:
            return len(self._m)


# ============================================================================ WebHook
class WebHookBus:
    """ZLM 风格事件总线：本地回调 + 可选 HTTP POST 回调。"""
    EVENTS = ["on_publish", "on_play", "on_stream_changed",
              "on_stream_none_reader", "on_flow_report", "on_server_start"]

    def __init__(self, on_event=None, post_url=""):
        self.local_cb = on_event or (lambda name, data: None)
        self.post_url = post_url
        self.history = []
        self.lock = threading.Lock()

    def emit(self, name, data):
        rec = {"event": name, "time": _now(), "data": data}
        with self.lock:
            self.history.append(rec)
            if len(self.history) > 500:
                self.history.pop(0)
        try:
            self.local_cb(name, data)
        except Exception:
            pass
        if self.post_url:
            threading.Thread(target=self._post, args=(name, data), daemon=True).start()

    def _post(self, name, data):
        try:
            import urllib.request
            body = json.dumps({"event": name, "data": data}).encode("utf-8")
            req = urllib.request.Request(self.post_url.rstrip("/") + "/" + name,
                                         data=body, headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=3).read()
        except Exception:
            pass

    def recent(self, n=50):
        with self.lock:
            return list(self.history[-n:])


# ============================================================================ 协议输出
class Sink:
    kind = "base"

    def __init__(self, channel):
        self.channel = channel
        self.q = None
        self.thread = None
        self.running = False

    def start(self):
        self.q = self.channel.bus.subscribe()
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        pass

    def stop(self):
        self.running = False
        if self.q:
            # 消费者阻塞在 q.get()：先投哨兵唤醒，再退订。否则订阅移除后
            # bus.close() 的哨兵送不到这个队列，线程会永久挂住。
            try:
                self.q.put_nowait(None)
            except Exception:
                pass
            self.channel.bus.unsubscribe(self.q)


class UdpSink(Sink):
    def __init__(self, channel, targets, iface="", ttl=1):
        super().__init__(channel)
        self.targets = targets
        self.iface = iface
        self.ttl = ttl
        self.socks = []

    def start(self):
        for ip, port, mcast in self.targets:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
            except Exception:
                pass
            if mcast:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, struct.pack("B", self.ttl & 0xFF))
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, struct.pack("B", 0))
                if self.iface and self.iface != "0.0.0.0":
                    try:
                        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.iface))
                    except Exception:
                        pass
            self.socks.append((s, (ip, int(port))))
        super().start()

    def _run(self):
        while self.running:
            try:
                pkt = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if pkt is None:
                break
            for s, addr in self.socks:
                try:
                    s.sendto(pkt, addr)
                except Exception:
                    pass
        for s, _ in self.socks:
            try:
                s.close()
            except Exception:
                pass


class ProcSink(Sink):
    """TS→目标 的 ffmpeg 转封装子进程基类。"""
    def __init__(self, channel, cmd):
        super().__init__(channel)
        self.cmd = cmd
        self.proc = None

    def start(self):
        self.q = self.channel.bus.subscribe()
        self.running = True
        try:
            self.proc = track_proc(subprocess.Popen(self.cmd, stdin=subprocess.PIPE,
                                                    stdout=subprocess.DEVNULL,
                                                    stderr=subprocess.DEVNULL,
                                                    creationflags=CREATE_NO_WINDOW))
        except Exception as e:
            self.channel.log("[%s] 启动失败: %s" % (self.kind, e))
            self.running = False
            return
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        """批量写管道：原实现每 1316B 一次 write+flush，多流下系统调用风暴。
        攒够 SINK_BATCH_PKTS 个包或队列暂时排空时再一次性 write，显著降低
        上下文切换；bufsize=0 保证写入即刻进入子进程，不引入额外延迟。"""
        p = self.proc
        batch = bytearray()
        while self.running and p and p.poll() is None:
            try:
                pkt = self.q.get(timeout=0.5)
            except queue.Empty:
                if batch:
                    self._write_batch(p, batch)
                    batch.clear()
                continue
            if pkt is None:
                break
            batch.extend(pkt)
            # 尽量一次多取，达到批量阈值即写；非阻塞，取空就发。
            while len(batch) < SINK_BATCH_PKTS * CHUNK:
                try:
                    more = self.q.get_nowait()
                except Exception:
                    break
                if more is None:
                    self.running = False
                    break
                batch.extend(more)
            if len(batch) >= SINK_BATCH_PKTS * CHUNK or not self.running:
                self._write_batch(p, batch)
                batch.clear()
        if batch:
            self._write_batch(p, batch)
        self._cleanup()

    @staticmethod
    def _write_batch(p, data):
        try:
            p.stdin.write(bytes(data))
            p.stdin.flush()
        except Exception:
            raise

    def _cleanup(self):
        if self.proc:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
            except Exception:
                pass
            if self.proc.poll() is None:
                try:
                    self.proc.terminate()
                except Exception:
                    pass

    def stop(self):
        super().stop()
        self._cleanup()


class FlvSink(Sink):
    """TS→FLV 转封装，写入共享 FlvRing 供 HTTP-FLV / WS-FLV 拉流。"""
    kind = "flv"

    def __init__(self, channel, ring):
        super().__init__(channel)
        self.ring = ring
        self.proc = None

    def start(self):
        self.q = self.channel.bus.subscribe()
        self.running = True
        ff = self.channel.cfg["ffmpeg"]
        cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "mpegts",
               "-analyzeduration", "2000000", "-probesize", "2000000", "-i", "pipe:0",
               "-c", "copy", "-f", "flv", "pipe:1"]
        try:
            self.proc = track_proc(subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                                    stdout=subprocess.PIPE,
                                                    stderr=subprocess.DEVNULL, bufsize=0,
                                                    creationflags=CREATE_NO_WINDOW))
        except Exception as e:
            self.channel.log("[FLV] 启动失败: " + str(e))
            return
        threading.Thread(target=self._pump, daemon=True).start()
        self.thread = threading.Thread(target=self._feed, daemon=True)
        self.thread.start()

    def _feed(self):
        """与 ProcSink 同理：批量写转封装管道，避免每包一次 write 的系统调用开销。"""
        p = self.proc
        batch = bytearray()
        while self.running and p and p.poll() is None:
            try:
                pkt = self.q.get(timeout=0.5)
            except queue.Empty:
                if batch:
                    self._write_batch(p, batch)
                    batch.clear()
                continue
            if pkt is None:
                break
            batch.extend(pkt)
            while len(batch) < SINK_BATCH_PKTS * CHUNK:
                try:
                    more = self.q.get_nowait()
                except Exception:
                    break
                if more is None:
                    self.running = False
                    break
                batch.extend(more)
            if len(batch) >= SINK_BATCH_PKTS * CHUNK or not self.running:
                self._write_batch(p, batch)
                batch.clear()
        if batch:
            self._write_batch(p, batch)

    @staticmethod
    def _write_batch(p, data):
        try:
            p.stdin.write(bytes(data))
        except Exception:
            raise

    def _pump(self):
        p = self.proc
        try:
            while self.running and p and p.poll() is None:
                data = p.stdout.read(65536)
                if not data:
                    break
                self.ring.write(data)
        except Exception:
            pass

    def stop(self):
        super().stop()
        if self.proc:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
            except Exception:
                pass
            if self.proc.poll() is None:
                try:
                    self.proc.terminate()
                except Exception:
                    pass


class HlsSink(ProcSink):
    kind = "hls"

    def __init__(self, channel, hls_dir):
        ff = channel.cfg["ffmpeg"]
        os.makedirs(hls_dir, exist_ok=True)
        for f in os.listdir(hls_dir):
            if f.endswith((".ts", ".m3u8")):
                try:
                    os.remove(os.path.join(hls_dir, f))
                except Exception:
                    pass
        cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "mpegts",
               "-analyzeduration", "2000000", "-probesize", "2000000", "-i", "pipe:0",
               "-c", "copy", "-f", "hls", "-hls_time", "2", "-hls_list_size", "5",
               "-hls_flags", "delete_segments", os.path.join(hls_dir, "index.m3u8")]
        super().__init__(channel, cmd)


class RtmpSink(ProcSink):
    kind = "rtmp"

    def __init__(self, channel, url):
        ff = channel.cfg["ffmpeg"]
        cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-re", "-f", "mpegts",
               "-analyzeduration", "2000000", "-probesize", "2000000", "-i", "pipe:0",
               "-c", "copy", "-f", "flv", url]
        super().__init__(channel, cmd)


class SrtSink(ProcSink):
    kind = "srt"

    def __init__(self, channel, url):
        ff = channel.cfg["ffmpeg"]
        cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "mpegts",
               "-analyzeduration", "2000000", "-probesize", "2000000", "-i", "pipe:0",
               "-c", "copy", "-f", "mpegts", url]
        super().__init__(channel, cmd)


class RecordSink(Sink):
    kind = "record"

    def __init__(self, channel, path):
        super().__init__(channel)
        self.path = path
        self.fh = None

    def start(self):
        self.q = self.channel.bus.subscribe()
        self.running = True
        try:
            self.fh = open(self.path, "wb")
            self.channel.log("[录制] " + self.path)
        except Exception as e:
            self.channel.log("[录制] 无法打开: " + str(e))
            self.running = False
            return
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while self.running:
            try:
                pkt = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if pkt is None:
                break
            try:
                self.fh.write(pkt)
            except Exception:
                break
        if self.fh:
            try:
                self.fh.flush()
                self.fh.close()
            except Exception:
                pass

    def stop(self):
        super().stop()
        if self.fh:
            try:
                self.fh.close()
            except Exception:
                pass


class NdiSink(Sink):
    """NDI 发送：TS → ffmpeg 解码 rawvideo/pcm → NDI SDK。"""
    kind = "ndi"

    def __init__(self, channel):
        super().__init__(channel)
        self.procs = []
        self.sender = None

    def start(self):
        if not ndi_available():
            self.channel.log("[NDI] 本机未安装 NDI Runtime，已跳过 NDI 输出（不影响其它协议）")
            return
        try:
            import ndi_bridge as N
        except Exception as e:
            self.channel.log("[NDI] 模块加载失败: " + str(e))
            return
        c = self.channel.cfg
        w, h, fps = int(c["width"]), int(c["height"]), int(c["fps"])
        name = c.get("ndi_name", "AI-VOX3").strip() or "AI-VOX3"
        try:
            self.sender = N.NdiSender(name, w, h, fps=fps, on_log=self.channel.log)
        except Exception as e:
            self.channel.log("[NDI] 创建失败: " + str(e))
            return
        ff = c["ffmpeg"]
        vcmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "mpegts",
                "-analyzeduration", "2000000", "-probesize", "2000000", "-i", "pipe:0",
                "-an", "-vf", "scale=%d:%d" % (w, h), "-pix_fmt", "bgrx", "-f", "rawvideo", "pipe:1"]
        acmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "mpegts",
                "-analyzeduration", "2000000", "-probesize", "2000000", "-i", "pipe:0",
                "-vn", "-ar", "48000", "-ac", "2", "-f", "s16le", "pipe:1"]
        try:
            pv = track_proc(subprocess.Popen(vcmd, stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, bufsize=0,
                                             creationflags=CREATE_NO_WINDOW))
            pa = track_proc(subprocess.Popen(acmd, stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, bufsize=0,
                                             creationflags=CREATE_NO_WINDOW))
        except Exception as e:
            self.channel.log("[NDI] 解码进程失败: " + str(e))
            return
        self.procs = [pv, pa]
        # 修复：视频/音频解码器必须各自订阅独立的 TS 队列。
        # 若共用一个 q，两个 _feed 线程会抢同一个包，导致每包只进一个解码器，
        # 视频、音频都拿到半截流而无法解码。TsBus.write 会广播给每个订阅者。
        self.q_video = self.channel.bus.subscribe()
        self.q_audio = self.channel.bus.subscribe()
        self.running = True
        threading.Thread(target=self._feed, args=(pv, self.q_video), daemon=True).start()
        threading.Thread(target=self._feed, args=(pa, self.q_audio), daemon=True).start()
        threading.Thread(target=self._video, args=(pv,), daemon=True).start()
        threading.Thread(target=self._audio, args=(pa,), daemon=True).start()
        self.channel.log("[NDI] 已发送源，OBS/vMix 可发现: " + name)

    def _feed(self, p, q):
        while self.running:
            try:
                pkt = q.get(timeout=0.5)
            except queue.Empty:
                continue
            if pkt is None:
                break
            try:
                p.stdin.write(pkt)
                p.stdin.flush()
            except Exception:
                break

    @staticmethod
    def _read_full(stream, size):
        """管道读满 size 字节再返回；bufsize=0 下单次 read() 不保证读满，
        短读曾被误判为 EOF 导致首帧即退出。EOF 时返回已读到的短数据。"""
        buf = bytearray()
        while len(buf) < size:
            chunk = stream.read(size - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
        return bytes(buf)

    def _video(self, p):
        w, h = int(self.channel.cfg["width"]), int(self.channel.cfg["height"])
        fs = w * h * 4
        try:
            while self.running:
                data = self._read_full(p.stdout, fs)
                if not data:
                    break
                if len(data) < fs:      # 真正 EOF
                    break
                if self.sender:
                    self.sender.feed_video(data, fourcc=7)
        except Exception:
            pass

    def _audio(self, p):
        block = 48000 * 2 * 2 // 50
        try:
            while self.running:
                data = self._read_full(p.stdout, block)
                if not data:
                    break
                if self.sender:
                    self.sender.feed_audio(data, sample_rate=48000, channels=2)
        except Exception:
            pass

    def stop(self):
        super().stop()
        # 退订两个独立队列，避免 stop 后总线仍持有已废弃订阅者（内存泄漏）。
        bus = getattr(self.channel, "bus", None)
        for q in (getattr(self, "q_video", None), getattr(self, "q_audio", None)):
            if q is not None and bus is not None:
                try:
                    bus.unsubscribe(q)
                except Exception:
                    pass
        if self.sender:
            try:
                self.sender.close()
            except Exception:
                pass
        for p in self.procs:
            try:
                if p.stdin:
                    p.stdin.close()
            except Exception:
                pass
            if p.poll() is None:
                try:
                    p.terminate()
                except Exception:
                    pass


# ============================================================================ 通道
class MediaChannel:
    """一个工作通道 = 输入源 + 一次编码 + TS 总线 + 一组协议输出。"""
    def __init__(self, server, cfg):
        self.server = server
        self.cfg = dict(cfg)
        self.bus = TsBus()
        self.proc = None
        self.stop_evt = threading.Event()
        self.sinks = []
        self.bytes_total = 0
        self.pkts = 0
        self.stat_lock = threading.Lock()
        self.last_stat = (0.0, 0)
        self.mbps = 0.0
        self._last_err = ""
        # ---- v6 通道独立控制 ----
        self.state = "idle"                       # idle/starting/running/stopping/error/retrying
        self.enabled = bool(cfg.get("enabled", True))
        self.autostart = bool(cfg.get("autostart", False))
        self.service_port = int(cfg.get("service_port", 0) or 0)
        self.service = None
        self.service_thread = None
        self.started_at = 0.0
        self.restart_count = 0
        self.last_error = ""
        self.manual_stop = False
        self._watchdog_thread = None
        self._generation = 0                       # 每次 start 递增，防止旧 watchdog 误重启
        self._failover_attempts = 0                # v7：启动失败时切备源重试上限（避免无限重启）

    def log(self, s):
        self.server.log("[%s/%s] %s" % (self.cfg.get("app", "live"),
                                        self.cfg.get("stream", "?"), s))

    def origin_url(self):
        src = self.cfg.get("source", "test")
        if src == "test":
            return "lavfi://testsrc2+sine"
        if src == "url":
            return self.cfg.get("url", "")
        if src == "camera":
            return self.cfg.get("resolved_camera_url", self.cfg.get("camera_url", ""))
        if src == "ndi":
            return "ndi://" + self.cfg.get("ndi_device", "")
        return "device://" + src

    def stats(self):
        with self.stat_lock:
            d = {"mbps": round(self.mbps, 3), "mb": round(self.bytes_total / 1048576.0, 2),
                 "packets": self.pkts, "bytes": self.bytes_total}
        # v12：附带总线丢包健康度，多流卡顿可定位是"源慢"还是"某出口慢"
        try:
            d["bus"] = self.bus.health()
        except Exception:
            pass
        return d

    # ---------------------------------------------------------------- 输入构建
    def _resolve_input_cfg(self, base):
        """v7：绑定了有效 Source 时用其 cfg 合成输入配置；配了 relay_from 时用上游本机地址。
        否则原样返回 base —— 旧配置（无 sources/active_source/relay_from）完全回退 v6 行为。"""
        c = base
        pool = getattr(self.server, "sources", None)
        sid = (base.get("active_source") or "").strip()
        src_obj = pool.get(sid) if (pool is not None and sid) else None
        if src_obj and src_obj.get("enabled", True):
            c = self._source_to_cfg(src_obj, base)
        relay = (c.get("relay_from") or "").strip()
        if relay:
            url = self._relay_url(relay)
            if url:
                d = dict(c)
                d["source"] = "url"
                d["url"] = url
                c = d
        return c

    def _source_to_cfg(self, src, base):
        """把 Source（顶层 url/device + cfg 片段）映射成 v6 通道 cfg 字段。"""
        c = dict(base)
        scfg = dict(src.get("cfg") or {})
        c.update(scfg)
        t = (src.get("type") or "test").lower()
        url = (src.get("url") or "").strip()
        dev = (src.get("device") or "").strip()
        if url:
            if t == "camera":
                c["camera_url"] = url
            else:
                c["url"] = url
        if dev:
            if t == "ndi":
                c["ndi_device"] = dev
                c["vdevice"] = dev
            elif t == "capture":
                c["vdevice"] = dev
                c.setdefault("camera", dev)
        if t == "relay":
            c["source"] = "url"
            if not c.get("url"):
                c["url"] = src.get("url") or scfg.get("relay_from") or ""
        else:
            c["source"] = t if t in ("test", "capture", "screen", "camera", "ndi", "url", "soundcard") else "test"
        return c

    def _relay_url(self, relay):
        """级联：上游通道 key → 本机 HTTP-TS 地址；已是 URL 则原样使用。"""
        r = (relay or "").strip()
        if not r:
            return ""
        if "://" in r:
            return r
        s = self.server.registry.get_by_key(r)
        if not s and "/" in r:
            app, stream = r.split("/", 1)
            s = self.server.registry.get(app, stream)
        if s:
            return "http://127.0.0.1:%d/%s/%s.ts" % (self.server.http_port, s.app, s.stream)
        return ""

    def _input_args(self):
        c = self._resolve_input_cfg(self.cfg)
        src = c["source"]
        # 默认：视频在输入0、音频在输入1（本地采集/测试源）。
        # url/camera 探测到源音轨时会改写为 0:a:0（原源透传）。
        self._audio_map = "1:a:0"
        # v10：声卡采集/共用。_src_has_audio 供 auto 模式判断"源是否自带音轨"。
        self._src_has_audio = False
        self._audio_filter = ""
        if src == "test":
            v = "testsrc2=size=%dx%d:rate=%d" % (int(c["width"]), int(c["height"]), int(c["fps"]))
            a = "sine=frequency=1000:sample_rate=48000"
            self._src_has_audio = True
            return ["-f", "lavfi", "-i", v, "-f", "lavfi", "-i", a]
        if src == "soundcard":
            # 独立声卡源：声卡只有音频，主干强制 map 0:v:0，因此垫一路黑场视频，
            # 保证 H.264+AAC/TS 结构与其它来源完全一致，全协议输出均可直接复用。
            dev = (c.get("soundcard") or "").strip()
            if not dev or dev in ("（无）", "none", "None"):
                raise RuntimeError("声卡来源需选择声卡设备（dshow 设备名）")
            v = "color=c=black:s=%dx%d:r=%d" % (
                int(c["width"]), int(c["height"]), int(c["fps"]))
            self._audio_map = "1:a:0"
            self._src_has_audio = True
            self.log("[声卡] 独立声卡源，采集设备: " + dev)
            return ["-f", "lavfi", "-i", v, "-f", "dshow", "-i", "audio=" + dev]
        if src == "capture":
            dev = (c.get("vdevice") or c.get("camera") or "").strip()
            mic = (c.get("mic") or "").strip()
            if not dev or dev == "（无）":
                raise RuntimeError("本机采集需选择摄像头/采集卡")
            args = ["-f", "dshow", "-i", "video=" + dev]
            if mic and mic != "（无）":
                args += ["-f", "dshow", "-i", "audio=" + mic]
                self._src_has_audio = True
            else:
                args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            return args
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
            aud = c.get("screen_audio", "none")
            if aud and aud != "none":
                args += ["-f", "dshow", "-i", "audio=" + aud]
                self._src_has_audio = True
            else:
                args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            return args
        if src == "camera":
            url = (c.get("camera_url") or "").strip()
            if not url:
                url = camera_presets.build_url(
                    brand=c.get("brand", "hikvision"), ip=c.get("ip", ""),
                    user=c.get("user", ""), pwd=c.get("pwd", ""), port=c.get("rtsp_port"),
                    channel=int(c.get("channel", 1) or 1), stream=c.get("stream_type", "main"),
                    use_ipc=bool(c.get("use_ipc", False)), auth=c.get("auth", "digest"))
            if not url or "://" not in url:
                raise RuntimeError("摄像头 URL 为空或非法，请填写 IP")
            c["resolved_camera_url"] = url
            self.log("[摄像头] " + url.replace(c.get("pwd", ""), "***" if c.get("pwd") else ""))
            # 源自带音轨：只留源输入(0)，音视频都从 0 取；否则补 anullsrc 备选音源
            if probe_has_audio(url):
                self._audio_map = "0:a:0"
                self._src_has_audio = True
                self.log("[摄像头] 检测到源音轨，使用原源音频")
                return ["-rtsp_transport", "tcp", "-i", url]
            self._audio_map = "1:a:0"
            return ["-rtsp_transport", "tcp", "-i", url,
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono"]
        if src == "ndi":
            dev = (c.get("ndi_device") or "").strip()
            if not dev or dev == "（无）":
                raise RuntimeError("未选择 NDI 源")
            args = ["-f", "dshow", "-i", "video=" + dev]
            nda = (c.get("ndi_audio") or "").strip()
            if nda and nda != "（无）":
                args += ["-f", "dshow", "-i", "audio=" + nda]
                self._src_has_audio = True
            else:
                args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            return args
        if src == "url":
            url = (c.get("url") or "").strip()
            if not url:
                raise RuntimeError("请填写拉流 URL")
            # 源自带音轨（如本系统的 HLS/TS、带音的 RTSP）：直接透传原源音频。
            # 探测失败/无音轨才回退到 anullsrc 备选，保证输出仍有 AAC 音轨。
            if probe_has_audio(url):
                self._audio_map = "0:a:0"
                self._src_has_audio = True
                self.log("[拉流] 检测到源音轨，使用原源音频: " + url[:100])
                return ["-i", url]
            self._audio_map = "1:a:0"
            return ["-i", url, "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono"]
        raise RuntimeError("未知输入源: " + str(src))

    def _apply_soundcard(self, args):
        """v10：把「附加声卡」叠加到任意来源的音频上。

        soundcard_mode:
          off/空  仅源音（不采集声卡，保持原有行为）
          only    仅声卡音（丢弃源音）
          mix     源音 + 声卡音 amix 混合
          auto    源有音轨→用源音；源无音轨→用声卡（自动补位）
        独立 soundcard 来源本身就是声卡，此处跳过避免重复采集。
        """
        c = self.cfg
        mode = str(c.get("soundcard_mode", "off") or "off").strip().lower()
        dev = (c.get("soundcard") or "").strip()
        # 非法/未知 mode 一律按 off 处理，绝不启用声卡（安全回退，避免误采集）
        if mode not in ("off", "", "none", "no", "mix", "only", "auto"):
            mode = "off"
        if (not dev or mode in ("off", "", "none", "no") or
                c.get("source") == "soundcard"):
            return args
        has_audio = getattr(self, "_src_has_audio", False)
        if mode == "auto" and has_audio:
            self.log("[声卡] auto 模式：源已自带音轨，保留原源音频")
            return args
        # 声卡作为新增输入，索引 = 追加前的 -i 数量
        sc_idx = args.count("-i")
        sc_audio = "%d:a:0" % sc_idx
        src_audio = getattr(self, "_audio_map", "1:a:0")
        args = args + ["-f", "dshow", "-i", "audio=" + dev]
        if mode == "mix":
            self._audio_filter = (
                "[%s][%s]amix=inputs=2:duration=first:dropout_transition=0[a]"
                % (src_audio, sc_audio))
            self._audio_map = "[a]"
            self.log("[声卡] 混音模式：源音 + 声卡(%s)" % dev)
        else:
            self._audio_map = sc_audio
            self.log("[声卡] %s 模式：使用声卡(%s)" % (mode, dev))
        return args

    def _encode_cmd(self):
        c = self.cfg
        cmd = [c["ffmpeg"], "-hide_banner", "-loglevel", "warning", "-y"]
        if c.get("realtime", True) and c["source"] in ("test", "url", "camera"):
            cmd += ["-re"]
        cmd += self._apply_soundcard(self._input_args())
        vcodec = c.get("vcodec", "libx264")
        gop = max(10, int(c["fps"]) * 2)
        cmd += ["-c:v", vcodec, "-pix_fmt", "yuv420p"]
        if vcodec == "libx264":
            # 多流稳定：ultrafast 默认开满所有逻辑核，N 路并发时线程超订
            # (N×核数) 会造成调度抖动与卡顿。限制每路编码线程数，默认 2，
            # 既能满足实时编码，又能把总线程控制在可控范围。
            try:
                threads = max(1, min(8, int(c.get("enc_threads", 2) or 2)))
            except Exception:
                threads = 2
            # v12 画质档位：ultrafast 关闭了 CABAC/deblock 等，画质损失明显。
            #   speed    = 原 ultrafast，多流极端压力时使用
            #   balanced = veryfast + AQ，画质明显提升且 CPU 可控（默认）
            #   quality  = faster + deblock/AQ，清晰度最佳，CPU 较高（少流）
            quality = str(c.get("quality", "balanced") or "balanced").strip().lower()
            if quality not in ("speed", "balanced", "quality"):
                quality = "balanced"
            qmap = {
                "speed": ("ultrafast", "keyint=%d:repeat-headers=1" % gop),
                # aq-mode=2 自动方差 AQ 提升暗部/细节；aq-strength 适度避免噪点放大
                "balanced": ("veryfast", "keyint=%d:repeat-headers=1:aq-mode=2:aq-strength=1.0" % gop),
                # deblock=1,1 保留环内滤波去块效应；psy 提升主观细节
                "quality": ("faster", "keyint=%d:repeat-headers=1:aq-mode=2:aq-strength=1.1:"
                                      "deblock=1,1:psy-rd=1.0,0.15" % gop),
            }
            preset, xparams = qmap[quality]
            cmd += ["-preset", preset, "-tune", "zerolatency",
                    "-threads", str(threads), "-x264-params", xparams]
        elif vcodec == "h264_nvenc":
            cmd += ["-preset", "p1", "-tune", "ll", "-g", str(gop), "-repeat-headers", "1"]
        elif vcodec == "h264_qsv":
            cmd += ["-preset", "veryfast", "-g", str(gop)]
        else:
            cmd += ["-g", str(gop)]
        cmd += ["-b:v", "%dk" % int(c["vbitrate"]),
                "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
                "-vf", "fps=%d,scale=%d:%d" % (int(c["fps"]), int(c["width"]), int(c["height"]))]
        if int(c.get("seconds", 0) or 0) > 0:
            cmd += ["-t", str(int(c["seconds"]))]
        # 音频映射由 _input_args / _apply_soundcard 决定：
        # 源自带音轨走 0:a:0（原源转发），否则走 1:a:0（备选音），
        # 声卡混音模式走 [a]（filter_complex 输出）。
        audio_map = getattr(self, "_audio_map", "1:a:0")
        af = getattr(self, "_audio_filter", "")
        if af:
            cmd += ["-filter_complex", af]
        cmd += ["-map", "0:v:0", "-map", audio_map, "-f", "mpegts", "pipe:1"]
        return cmd

    # ---------------------------------------------------------------- 生命周期
    def has_sink(self, kind):
        return any(s.kind == kind for s in self.sinks)

    def start(self):
        if self.is_running():
            return True
        if not self.enabled:
            self.state = "idle"
            self.last_error = "通道已禁用"
            self.log("[控制] 通道已禁用，未启动")
            return False
        # v10.2：ffmpeg 是硬依赖。配置里的路径可能来自另一台机器，
        # 先回落本机探测；仍找不到就给一句人话，而不是让 Popen 抛 WinError。
        ff = str(self.cfg.get("ffmpeg") or "")
        if (not ff) or (not os.path.isfile(ff)):
            self.cfg["ffmpeg"] = find_ffmpeg() or ""
        if not self.cfg["ffmpeg"]:
            self.state = "error"
            self.last_error = ("未找到 ffmpeg：请把 ffmpeg.exe 放到程序所在目录，"
                               "或重新运行安装包（安装包已内嵌 ffmpeg）")
            self.log("[启动失败] " + self.last_error)
            return False
        try:
            cmd = self._encode_cmd()
        except Exception as e:
            self.log("[启动失败] " + str(e))
            self._last_err = str(e)
            self.last_error = str(e)
            self.state = "error"
            # v7：来源配置失败时按 cfg.failover 切下一个备源再试一次（有次数上限）
            if self._try_failover_on_error():
                return self.start()
            return False
        # 重启时重建 TS 总线（close 后的 bus 不可复用）
        self.bus = TsBus()
        self.stop_evt.clear()
        self.manual_stop = False
        self.state = "starting"
        self._generation += 1
        self.log("[编码] H.264+AAC → TS 总线，一次编码多协议扇出")
        try:
            self.proc = track_proc(subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                                    stderr=subprocess.PIPE,
                                                    bufsize=0, creationflags=CREATE_NO_WINDOW))
        except Exception as e:
            self.log("[启动失败] " + str(e))
            self._last_err = str(e)
            self.last_error = str(e)
            self.state = "error"
            return False
        threading.Thread(target=self._pump_stderr, daemon=True).start()
        threading.Thread(target=self._dispatch, daemon=True).start()
        threading.Thread(target=self._stat_loop, daemon=True).start()
        self._setup_sinks()
        self.started_at = time.time()
        self.last_error = ""
        self.state = "running"
        self._failover_attempts = 0
        src = self.server.registry.get(self.cfg.get("app", "live"), self.cfg.get("stream", "?"))
        if src:
            self.server.hook.emit("on_publish", {"app": src.app, "stream": src.stream,
                                                  "originUrl": self.origin_url()})
        if self.cfg.get("watchdog", True):
            gen = self._generation
            t = threading.Thread(target=self._watchdog, args=(gen,), daemon=True)
            t.start()
            self._watchdog_thread = t
        return True

    def _watchdog(self, gen):
        """通道独立看门狗：编码进程意外退出时自动重连（最多 3 次）。
        v7：来源离线（编码进程退出是真实证据）且 cfg.failover 为真时先切备源再重启；
        用通道级 restart_count 上限避免无限重启，沿用 _generation 防止旧线程误重启。"""
        retries = 0
        while gen == self._generation and not self.stop_evt.wait(2.0):
            if self.state != "running":
                continue
            if self.proc is None or self.proc.poll() is None:
                continue
            if self.manual_stop or not self.enabled:
                return
            retries += 1
            self.restart_count += 1
            self.last_error = "编码进程意外退出(code=%s)，第 %d 次自动重连" % (self.proc.returncode, retries)
            self.log("[看门狗] " + self.last_error)
            self.state = "retrying"
            if retries > 3 or self.restart_count > 6:
                self.state = "error"
                self.last_error = "连续重连失败/超过上限，已停止自动重试"
                self.log("[看门狗] " + self.last_error)
                return
            try:
                self.stop(manual=False)
                time.sleep(1.5)
                if gen != self._generation:
                    return
                # v7：按 cfg.failover 切备源后再启动（restart_count 限制切换次数，避免无限重启）
                if (self.cfg.get("failover", True)
                        and (self.cfg.get("active_source") or "").strip()
                        and self.restart_count <= 3):
                    try:
                        self.failover()
                    except Exception:
                        pass
                self.start()
            except Exception as e:
                self.log("[看门狗] 重连异常: " + str(e))
            return

    def _setup_sinks(self):
        c = self.cfg
        outs = c.get("outputs", [])
        if "multicast" in outs or "unicast" in outs or "both" in outs:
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
            if targets:
                sk = UdpSink(self, targets, c.get("iface", ""), int(c.get("ttl", 1)))
                sk.kind = "udp"
                sk.start()
                self.sinks.append(sk)
                self.log("[UDP] " + ", ".join(("组播" if m else "单播") +
                                              " %s:%d" % (ip, pt) for ip, pt, m in targets))
        src = self.server.registry.get(c.get("app", "live"), c.get("stream", "?"))
        # v10.2：FLV / HLS 默认按需启动（第一次有人拉 .flv / .m3u8 才起转封装进程）。
        # 旧行为是「勾了输出就常驻一个 ffmpeg」，8 种输出全开时每通道 5~6 个进程，
        # 多通道叠加直接把机器拖慢。这里改为懒启动，需要常驻可设 eager_transcode=True。
        eager = bool(c.get("eager_transcode", EAGER_TRANSCODE))
        lazy_list = []
        if "flv" in outs:
            if eager:
                ring = FlvRing()
                if src:
                    src.flv_ring = ring
                sk = FlvSink(self, ring)
                sk.start()
                self.sinks.append(sk)
            else:
                lazy_list.append("HTTP-FLV")
        if "hls" in outs:
            if eager:
                hdir = os.path.join(self.server.hls_root, c.get("app", "live"), c.get("stream", "?"))
                if src:
                    src.hls_dir = hdir
                sk = HlsSink(self, hdir)
                sk.start()
                self.sinks.append(sk)
            else:
                lazy_list.append("HLS")
        if lazy_list:
            self.log("[按需] %s 转封装未常驻，首次拉流时自动启动（省 ffmpeg 进程）"
                     % " / ".join(lazy_list))
        if "rtmp" in outs and c.get("rtmp_url"):
            self.sinks.append(self._start_proc(RtmpSink(self, c["rtmp_url"])))
        if "srt" in outs and c.get("srt_url"):
            self.sinks.append(self._start_proc(SrtSink(self, c["srt_url"])))
        # 录制仅在显式指定路径时启用：旧实现缺省会录到 %TEMP%，无人值守时
        # 持续写盘既占磁盘也占 I/O，用户根本没意识到在录。
        if "record" in outs and (c.get("record_path") or "").strip():
            sk = RecordSink(self, c["record_path"])
            sk.start()
            self.sinks.append(sk)
        elif "record" in outs:
            self.log("[录制] 未指定录制路径，跳过录制（可在通道参数里填写路径开启）")
        if "ndi" in outs:
            sk = NdiSink(self)
            sk.start()
            self.sinks.append(sk)

    def ensure_flv(self):
        """v8.8 懒启动 HTTP-FLV 转封装：谁拉谁触发，不必事先勾选 flv 输出。

        多个客户端并发拉取时用 stat_lock 保证只启动一个 FlvSink；挂进 sinks
        后由通道 stop() 统一清理。返回 flv_ring（失败返回 None）。
        """
        app, stream = self.cfg.get("app", "live"), self.cfg.get("stream", "?")
        src = self.server.registry.get(app, stream)
        if not src or not self.is_running():
            return None
        with self.stat_lock:
            if src.flv_ring is None:
                ring = FlvRing()
                src.flv_ring = ring
                sk = FlvSink(self, ring)
                sk.start()
                self.sinks.append(sk)
                self.log("[FLV] 按需启动 TS→FLV 转封装 %s/%s" % (app, stream))
        return src.flv_ring

    def ensure_hls(self):
        """v8.8 懒启动 HLS 切片：首次拉 m3u8 时触发，无需事先勾选 hls 输出。"""
        app, stream = self.cfg.get("app", "live"), self.cfg.get("stream", "?")
        src = self.server.registry.get(app, stream)
        if not src or not self.is_running():
            return ""
        with self.stat_lock:
            if not src.hls_dir:
                hdir = os.path.join(self.server.hls_root, app, stream)
                src.hls_dir = hdir
                sk = HlsSink(self, hdir)
                sk.start()
                self.sinks.append(sk)
                self.log("[HLS] 按需启动 HLS 切片 %s/%s" % (app, stream))
        return src.hls_dir

    def _start_proc(self, sk):
        sk.start()
        return sk

    def _dispatch(self):
        proc = self.proc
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
                    self.bus.write(pkt)
                    with self.stat_lock:
                        self.bytes_total += len(pkt)
                        self.pkts += 1
            if buf:
                self.bus.write(bytes(buf))
                with self.stat_lock:
                    self.bytes_total += len(buf)
                    self.pkts += 1
        except Exception as e:
            self.log("[分发错误] " + str(e))
        finally:
            self.bus.close()
            self.log("[分发] 已停止")

    def _pump_stderr(self):
        p = self.proc
        try:
            for line in p.stderr:
                s = line.decode("utf-8", "replace").strip()
                if s:
                    self._last_err = s
                    if any(k in s.lower() for k in ("error", "invalid", "failed", "cannot")):
                        self.log("[ffmpeg] " + s)
        except Exception:
            pass

    def _stat_loop(self):
        last_t, last_b = time.time(), 0
        while not self.stop_evt.wait(1.0):
            with self.stat_lock:
                b = self.bytes_total
            now = time.time()
            self.mbps = (b - last_b) * 8 / max(0.001, now - last_t) / 1000000.0
            last_t, last_b = now, b
            src = self.server.registry.get(self.cfg.get("app", "live"), self.cfg.get("stream", "?"))
            if src and src.http_readers() == 0 and self.mbps > 0:
                pass

    def stop(self, manual=True):
        self.manual_stop = manual
        self.state = "stopping"
        self.stop_evt.set()
        # 清掉该通道的抓帧缓存，避免停止后仍返回上一帧旧画面
        try:
            snap_cache_clear(self._key())
        except Exception:
            pass
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        for s in self.sinks:
            try:
                s.stop()
            except Exception:
                pass
        self.sinks = []
        # 修复：懒启动的 FLV/HLS 进程随 sinks 一起被停掉了，但 StreamSource 上
        # 记录的 flv_ring / hls_dir 仍是旧值。若不清空，通道重启后 ensure_flv/
        # ensure_hls 见字段非空就不再拉起新转封装进程 → FLV/HLS 永久失效。
        # 这里同时 close ring 唤醒阻塞中的读者，让它们及时收到 EOF。
        src = self.server.registry.get(self.cfg.get("app", "live"),
                                       self.cfg.get("stream", "?"))
        if src is not None:
            ring = getattr(src, "flv_ring", None)
            if ring is not None:
                try:
                    ring.close()
                except Exception:
                    pass
            src.flv_ring = None
            src.hls_dir = ""
        self.state = "idle"
        self.log("[系统] 已停止" if manual else "[系统] 清场完成，准备重连")

    def is_running(self):
        return self.proc is not None and self.proc.poll() is None

    # ---------------------------------------------------------------- v6 独立控制
    def restart(self):
        self.stop(manual=True)
        time.sleep(0.3)
        return self.start()

    # ---------------------------------------------------------------- v7 主备 / 级联
    def _key(self):
        return "%s/%s" % (self.cfg.get("app", "live"), self.cfg.get("stream", "?"))

    def _try_failover_on_error(self):
        """启动失败时若启用故障转移且还有备源，切下一个备源再试一次（有上限，避免无限重启）。"""
        if not self.cfg.get("failover", True):
            return False
        if not (self.cfg.get("active_source") or "").strip():
            return False
        if self._failover_attempts >= 3:
            return False
        old = (self.cfg.get("active_source") or "").strip()
        try:
            new = self.server.matrix.failover(self._key())
        except Exception:
            return False
        if not new or new == old:
            return False
        self._failover_attempts += 1
        self.cfg["active_source"] = new
        self.log("[故障转移] 启动失败，切换备源: " + str(new))
        return True

    def set_active_source(self, id):
        """UI/内部调用：切换到指定来源并（运行中）重启使生效。"""
        try:
            active = self.server.matrix.set_active(self._key(), id)
        except Exception:
            return None
        if active:
            self.cfg["active_source"] = active
            if self.is_running():
                self.restart()
        return active

    def failover(self):
        """主源故障时切换到下一个备源并（运行中）重启，返回新 active_source。"""
        try:
            active = self.server.matrix.failover(self._key())
        except Exception:
            return None
        if active:
            self.cfg["active_source"] = active
            self.last_error = "已切换到备源: " + str(active)
            self.log("[故障转移] " + self.last_error)
            if self.is_running():
                self.restart()
        return active

    def set_enabled(self, on):
        self.enabled = bool(on)
        self.cfg["enabled"] = self.enabled
        if not self.enabled and self.is_running():
            self.stop(manual=True)
        elif self.enabled and self.autostart and not self.is_running():
            self.start()
        return self.enabled

    def set_autostart(self, on):
        self.autostart = bool(on)
        self.cfg["autostart"] = self.autostart
        return self.autostart

    def set_cfg(self, patch, apply_now=False):
        """独立改本通道配置；apply_now=True 时自动重启使配置生效。"""
        self.cfg.update(patch or {})
        if "enabled" in (patch or {}):
            self.enabled = bool(patch["enabled"])
        if "autostart" in (patch or {}):
            self.autostart = bool(patch["autostart"])
        was_running = self.is_running()
        if apply_now and was_running:
            self.restart()
        return True

    def control_info(self):
        st = self.stats()
        key = "%s/%s" % (self.cfg.get("app", "live"), self.cfg.get("stream", "?"))
        return OrderedDict([
            ("key", key), ("app", self.cfg.get("app", "live")),
            ("stream", self.cfg.get("stream", "?")),
            ("name", self.cfg.get("name", key)),
            ("scene", self.cfg.get("scene_name", self.cfg.get("scene", "自定义"))),
            ("enabled", self.enabled), ("autostart", self.autostart),
            ("state", self.state), ("running", self.is_running()),
            ("source", self.cfg.get("source", "test")),
            ("outputs", list(self.cfg.get("outputs", []))),
            ("service_port", self.service_port),
            ("service_online", self.service is not None),
            ("uptime", int(time.time() - self.started_at) if self.is_running() else 0),
            ("restart_count", self.restart_count),
            ("last_error", self.last_error or self._last_err),
            ("stats", st),
            ("watchdog", bool(self.cfg.get("watchdog", True))),
        ])

    def open_service(self, port=None):
        """为单通道开一个独立 HTTP 服务端口（独立 REST API + 独立拉流地址）。"""
        if self.service:
            return self.service_port
        port = int(port or self.service_port or 0)
        if not port:
            base = 8100 + int(self.cfg.get("index", 1) or 1)
            port = base
            for _ in range(50):
                try:
                    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    s.bind(("0.0.0.0", port))
                    s.close()
                    break
                except Exception:
                    port += 1
        try:
            key = "%s/%s" % (self.cfg.get("app", "live"), self.cfg.get("stream", "?"))
            srv = ApiServer(("0.0.0.0", port), self.server, scope_key=key)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            self.service, self.service_thread, self.service_port = srv, th, port
            self.cfg["service_port"] = port
            self.log("[独立服务] http://0.0.0.0:%d 已启动（仅 %s）" % (port, key))
            return port
        except Exception as e:
            self.last_error = "独立服务启动失败: " + str(e)
            self.log("[独立服务] " + self.last_error)
            return 0

    def close_service(self):
        if not self.service:
            return True
        try:
            self.service.shutdown()
            self.service.server_close()
        except Exception:
            pass
        self.service, self.service_thread = None, None
        self.log("[独立服务] 已关闭")
        return True


# ============================================================================ REST API + HTTP 拉流
class ApiServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, server, scope_key=""):
        self.zlm = server
        self.scope_key = scope_key       # 非空 = 通道独立服务，只暴露本通道
        super().__init__(addr, ApiHandler)


class ApiHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    @property
    def zlm(self):
        return self.server.zlm

    @property
    def scope(self):
        return getattr(self.server, "scope_key", "") or ""

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _ok(self, data=None):
        r = {"code": 0}
        if data is not None:
            r["data"] = data
        self._json(r)

    def _err(self, msg, code=-1):
        self._json({"code": code, "msg": msg})

    def _png(self, data):
        """输出单帧 PNG（监视预览用，浏览器 img 可直接显示）。"""
        body = bytes(data or b"")
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        q = lambda k, d="": (qs.get(k, [d])[0])

        if path.startswith("/index/api/"):
            self._api(path[len("/index/api/"):], q)
            return
        if path in ("/index", "/index/", "/"):
            self._index_page()
            return
        # 通道独立服务：只允许访问本通道的流
        if self.scope:
            st = self.scope.split("/")[-1]
            if ("/%s/" % st) not in path and ("/%s." % st) not in path:
                self.send_error(404, "channel scope")
                return
        # 拉流
        if path.endswith(".flv"):
            self._flv(path)
            return
        if path.endswith(".ts") and "/live/" in path:
            # 关键：HLS 分片 /live/<stream>/indexN.ts 也是 .ts 结尾，但绝不能
            # 当 HTTP-TS 单流处理（那样会把 indexN 当流名 → 404 no such ts stream）。
            # 过滤空串后：3 段(live/<stream>/<seg>.ts) 是 HLS 分片，2 段(live/<stream>.ts) 是单流。
            segs = [p for p in path.split("/") if p]
            if len(segs) >= 3 and segs[0] == "live":
                self._hls(path)
            else:
                self._ts(path)
            return
        if path.endswith(".m3u8") or "/live/" in path:
            self._hls(path)
            return
        self.send_error(404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if not parsed.path.startswith("/index/api/"):
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b""
        params = {}
        ctype = self.headers.get("Content-Type", "")
        try:
            if "json" in ctype and raw:
                params = json.loads(raw.decode("utf-8"))
            else:
                params = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode("utf-8")).items()}
        except Exception:
            params = {}
        self._api(parsed.path[len("/index/api/"):], lambda k, d="": params.get(k, d))

    # ---------------------------------------------------------------- API 分发
    def _api(self, name, q):
        zlm = self.zlm
        reg = zlm.registry
        scope = self.scope
        try:
            if name == "getApiList":
                self._ok(list(zlm.API_LIST))
            elif name == "getMonitorList":
                # v8.8：本机显示器列表（含副屏负坐标），供桌面/WEB 屏幕选择下拉共用
                mons = SC.list_monitors() if SC else []
                self._ok({"monitors": mons, "virtual": SC.virtual_desktop() if SC else {},
                          "available": bool(mons)})
            elif name == "getWindowList":
                # v8.8：本机可见窗口列表，供「程序界面获取」下拉共用
                wins = SC.list_windows() if SC else []
                self._ok({"windows": wins, "available": bool(wins)})
            elif name == "getAudioDevices":
                # v10：ffmpeg dshow 可采集音频设备（含 USB 声卡），桌面/WEB 声卡下拉共用
                try:
                    import audio_devices as AD
                    devs = AD.dshow_audio_devices(refresh=str(q("refresh", "")).lower()
                                                  in ("1", "true", "yes", "on"))
                    self._ok({"devices": devs, "available": bool(devs),
                              "ffmpeg": AD.find_ffmpeg_exe()})
                except Exception as ex:
                    self._ok({"devices": [], "available": False, "error": str(ex)})
            elif name == "version":
                self._ok({"version": VERSION, "server": "AI-VOX3 MediaServer", "arch": "single-server/multi-channel"})
            elif name == "getServerConfig":
                self._ok(zlm.config_view())
            elif name == "getMediaList":
                schema = q("schema")
                app = q("app")
                stream = q("stream")
                data = []
                ip = zlm.http_ip()
                for src in reg.values():
                    if scope and src.key != scope:
                        continue
                    if app and src.app != app:
                        continue
                    if stream and src.stream != stream:
                        continue
                    data.append(src.info(ip))
                self._ok(data)
            elif name == "isMediaOnline":
                src = reg.get(q("app", "live"), q("stream"))
                self._ok({"online": bool(src and src.channel.is_running())})
            elif name == "getMediaInfo":
                src = reg.get(q("app", "live"), q("stream"))
                if not src:
                    self._err("stream not found")
                else:
                    self._ok(src.info(zlm.http_ip()))
            elif name == "getStreamUrl":
                src = reg.get(q("app", "live"), q("stream"))
                if not src:
                    self._err("stream not found")
                else:
                    self._ok(src.urls(zlm.http_ip()))
            elif name == "getSnapshot":
                # 矩阵右键监视：从运行中通道抓一帧 PNG。无 CDN/插件，img 标签可直接显示。
                key = q("key") or (q("app", "live") + "/" + q("stream"))
                ch = zlm.channel_by_key(key)
                src = reg.get_by_key(key)
                if not ch and not src:
                    self._err("channel not found")
                    return
                if ch and not ch.is_running():
                    self._err("channel not running")
                    return
                if (not ch) and (not src.channel.is_running()):
                    self._err("channel not running")
                    return

                def _dim(v, default, lo, hi):
                    try:
                        return max(lo, min(hi, int(v)))
                    except Exception:
                        return default

                # 上限放宽到 1280x720：矩阵小图仍传 320x180，专门播放器传 960x540
                try:
                    data = zlm.snapshot_png(key, _dim(q("w"), 320, 64, 1280),
                                            _dim(q("h"), 180, 48, 720))
                except Exception as e:
                    self._err(str(e) or "snapshot failed")
                    return
                self._png(data)
            elif name == "getStatistic":
                self._ok(zlm.statistic())
            elif name == "getDashboard":
                self._ok(zlm.dashboard())
            elif name == "getHookEvents":
                self._ok(zlm.hook.recent(int(q("n", "50") or 50)))
            # ---------------- v11：缓存管理（WEB 面板） ----------------
            elif name == "getCacheInfo":
                self._ok(zlm.cache.scan())
            elif name == "cleanCache":
                cats_raw = q("categories", "")
                cats = [c.strip() for c in cats_raw.split(",") if c.strip()] or None
                force = str(q("force", "")).lower() in ("1", "true", "yes", "on")
                self._ok(zlm.cache.clean(categories=cats, force=force))
            elif name == "setCacheConfig":
                patch = {}
                for k in ("enabled", "keep_minutes", "max_mb", "interval_sec"):
                    if q(k) is not None and q(k) != "":
                        patch[k] = q(k)
                ok, msg = zlm.cache.configure(patch)
                self._ok({"ok": ok, "msg": msg, "config": zlm.cache.config()}) if ok else self._err(msg)
            elif name == "getCacheConfig":
                self._ok(zlm.cache.config())
            # ---------------- v6：格式清单 / 探测 / 场景 / 预设 ----------------
            elif name == "getAddressBook":
                key = q("key") or (q("app", "live") + "/" + q("stream"))
                src = reg.get_by_key(key)
                if not src:
                    self._err("stream not found")
                else:
                    self._ok(src.address_book(zlm.http_ip()))
            elif name == "getChannelList":
                self._ok([c.control_info() for c in zlm.channels
                          if not scope or c.control_info()["key"] == scope])
            elif name == "getChannelInfo":
                key = q("key") or (q("app", "live") + "/" + q("stream"))
                ch = zlm.channel_by_key(key)
                self._ok(ch.control_info()) if ch else self._err("channel not found")
            elif name == "getChannelConfig":
                # v7.4：完整配置（供 WEB/软件端把当前通道存为自定义场景）
                key = q("key") or (q("app", "live") + "/" + q("stream"))
                ch = zlm.channel_by_key(key)
                self._ok(dict(ch.cfg)) if ch else self._err("channel not found")
            elif name == "restartChannel":
                key = q("key") or (q("app", "live") + "/" + q("stream"))
                ch = zlm.channel_by_key(key)
                self._ok({"restarted": ch.restart()}) if ch else self._err("channel not found")
            elif name == "enableChannel":
                key = q("key") or (q("app", "live") + "/" + q("stream"))
                on = str(q("enable", "1")).lower() in ("1", "true", "yes", "on")
                ch = zlm.channel_by_key(key)
                self._ok({"enabled": ch.set_enabled(on)}) if ch else self._err("channel not found")
            elif name == "setAutostart":
                key = q("key") or (q("app", "live") + "/" + q("stream"))
                on = str(q("enable", "1")).lower() in ("1", "true", "yes", "on")
                ch = zlm.channel_by_key(key)
                self._ok({"autostart": ch.set_autostart(on)}) if ch else self._err("channel not found")
            elif name == "setChannelConfig":
                key = q("key") or (q("app", "live") + "/" + q("stream"))
                ch = zlm.channel_by_key(key)
                if not ch:
                    self._err("channel not found")
                else:
                    patch = {}
                    for k in ("outputs", "source", "url", "rtmp_url", "srt_url", "ndi_name",
                              "group", "unicast", "width", "height", "fps", "vbitrate", "vcodec",
                              "quality", "enc_threads",   # v12：画质档位 / 编码线程上限
                              # v7.2：WEB 全功能配置台字段（采集卡/屏幕框选/编码等）
                              "name", "vdevice", "mic", "ndi_device", "ndi_audio",
                              "screen_mode", "screen_region", "window_title", "screen_audio",
                              "soundcard", "soundcard_mode",
                              "port", "iface", "ttl", "record_path", "seconds", "camera_url",
                              "brand", "ip", "user", "pwd", "rtsp_port", "channel", "stream_type", "use_ipc"):
                        if q(k, None) not in (None, ""):
                            v = q(k)
                            if k in ("width", "height", "fps", "vbitrate", "port", "rtsp_port",
                                     "channel", "ttl", "seconds", "enc_threads"):
                                try:
                                    v = int(v)
                                except Exception:
                                    pass
                            if k == "use_ipc" and isinstance(v, str):
                                v = v.lower() in ("1", "true", "yes", "on")
                            patch[k] = v
                    if isinstance(patch.get("outputs"), str):
                        patch["outputs"] = [x.strip() for x in patch["outputs"].split(",") if x.strip()]
                    ch.set_cfg(patch, apply_now=str(q("restart", "")).lower()
                               in ("1", "true", "yes", "on"))
                    zlm.mark_dirty()
                    self._ok(ch.control_info())
            elif name == "saveConfig":
                self._ok({"saved": zlm.save_state()})
            elif name == "loadConfig":
                self._ok({"loaded": zlm.load_state()})
            elif name == "addChannel" or name == "addStreamProxy":
                self._api_add_channel(q)
            elif name == "delChannel" or name == "delStreamProxy":
                key = q("key") or (q("app", "live") + "/" + q("stream"))
                ok = zlm.del_channel(key)
                self._ok({"deleted": ok}) if ok else self._err("channel not found")
            elif name == "startChannel":
                key = q("key") or (q("app", "live") + "/" + q("stream"))
                ch = self._channel_by_key(key)
                if not ch:
                    self._err("channel not found")
                else:
                    self._ok({"started": ch.start()})
            elif name == "stopChannel":
                key = q("key") or (q("app", "live") + "/" + q("stream"))
                ch = self._channel_by_key(key)
                if not ch:
                    self._err("channel not found")
                else:
                    ch.stop()
                    self._ok({"stopped": True})
            elif name == "getSourceList":
                self._ok(zlm.sources.to_list())
            elif name == "getSourceInfo":
                s = zlm.sources.get(q("id", ""))
                self._ok(s) if s else self._err("source not found")
            elif name == "addSource":
                cfg = {"name": q("name", ""), "type": q("type", "test"),
                       "format": q("format", ""), "url": q("url", ""),
                       "device": q("device", ""), "tags": q("tags", ""),
                       "enabled": str(q("enabled", "true")).lower()
                                 in ("1", "true", "yes", "on")}
                cfgtxt = q("cfg", "")
                if cfgtxt:
                    try:
                        parsed = json.loads(cfgtxt) if isinstance(cfgtxt, str) else cfgtxt
                        # 只允许 dict：非法类型会退化成 {}，避免后续 .get 抛裸异常
                        cfg["cfg"] = parsed if isinstance(parsed, dict) else {}
                    except Exception:
                        cfg["cfg"] = {}
                # WEB 端与主界面一致：camera 只给 IP/账号/密码时自动拼 RTSP
                if not cfg["url"] and cfg["type"] == "camera":
                    sc = cfg.get("cfg") or {}
                    # custom 品牌必须用手填完整地址，不能用预设路径硬拼
                    if (isinstance(sc, dict) and str(sc.get("brand", "hikvision")) != "custom"
                            and str(sc.get("ip", "") or "").strip()):
                        try:
                            import camera_presets
                            cfg["url"] = camera_presets.build_url(
                                brand=sc.get("brand", "hikvision"), ip=sc["ip"],
                                user=sc.get("user", ""), pwd=sc.get("pwd", ""),
                                port=sc.get("rtsp_port"), channel=int(sc.get("channel", 1) or 1),
                                stream=sc.get("stream_type", "main"))
                            sc["camera_url"] = cfg["url"]
                        except Exception:
                            pass
                sid, err = zlm.add_source(cfg)
                self._ok({"id": sid}) if sid else self._err(err)
            elif name == "delSource":
                ok = zlm.del_source(q("id", ""))
                self._ok({"ok": ok}) if ok else self._err("source not found")
            elif name == "updateSource":
                patch = {}
                for k in ("name", "type", "format", "url", "device", "enabled",
                          "tags", "health", "cfg"):
                    v = q(k, None)
                    if v not in (None, ""):
                        patch[k] = v
                if "cfg" in patch and not isinstance(patch["cfg"], dict):
                    try:
                        parsed = (json.loads(patch["cfg"])
                                  if isinstance(patch["cfg"], str) else patch["cfg"])
                        # POST JSON 可能直接传 list/int，统一收敛成 dict
                        patch["cfg"] = parsed if isinstance(parsed, dict) else {}
                    except Exception:
                        patch["cfg"] = {}
                # camera 编辑：按 cfg 的 IP/品牌重算 URL（与主界面一致）
                cur = zlm.sources.get(q("id", "")) or {}
                ctype = patch.get("type", cur.get("type", ""))
                sc = patch.get("cfg") or (cur.get("cfg") or {})
                if (ctype == "camera" and isinstance(sc, dict)
                        and str(sc.get("brand", "hikvision")) != "custom"
                        and str(sc.get("ip", "") or "").strip()):
                    try:
                        import camera_presets
                        newurl = camera_presets.build_url(
                            brand=sc.get("brand", "hikvision"), ip=sc["ip"],
                            user=sc.get("user", ""), pwd=sc.get("pwd", ""),
                            port=sc.get("rtsp_port"), channel=int(sc.get("channel", 1) or 1),
                            stream=sc.get("stream_type", "main"))
                        # 只有 cfg 关键字段真的变了才算「变更」；回传原样 cfg
                        # 不得冲掉用户历史手填的 RTSP 地址。
                        prev_cfg = cur.get("cfg") or {}
                        watch = ("ip", "brand", "channel", "stream_type",
                                 "rtsp_port", "user", "pwd")
                        cfg_changed = any(
                            str(sc.get(k, "") or "") != str(prev_cfg.get(k, "") or "")
                            for k in watch)
                        if not patch.get("url") and (not cur.get("url") or cfg_changed):
                            patch["url"] = newurl
                        sc["camera_url"] = patch.get("url") or cur.get("url") or newurl
                        # cfg 未变则不整块写回，避免每次编辑都 mark_dirty / 重启通道
                        if not cfg_changed and "cfg" in patch:
                            del patch["cfg"]
                        else:
                            patch["cfg"] = sc
                    except Exception:
                        pass
                try:
                    s = zlm.sources.update(q("id", ""), patch)
                except ValueError as ve:
                    self._err(str(ve))
                    return
                if s:
                    zlm.mark_dirty()
                    restarted = zlm.restart_channels_of_source(q("id", ""))
                    if restarted:
                        zlm.log("[来源] %s 已更新，重启 %d 个使用该来源的通道：%s"
                                % (q("id", ""), len(restarted), ",".join(restarted)))
                    self._ok(s)
                else:
                    self._err("source not found")
            elif name == "probeSource":
                self._ok(zlm.sources.probe(q("id", "")))
            elif name == "probeAllSources":
                self._ok(zlm.sources.probe_all())
            # ---------------- v7：转发矩阵 / 拓扑 / 级联 / 格式 ----------------
            elif name == "getRouteMatrix":
                self._ok(zlm.matrix.matrix())
            elif name == "bindSource":
                src, channel = q("src", ""), q("channel", "")
                if not src or not channel:
                    self._err("src/channel required")
                else:
                    edge = zlm.matrix.bind(src, channel, q("role", "primary"))
                    zlm.mark_dirty()
                    self._ok(edge)
            elif name == "unbindSource":
                ok = zlm.matrix.unbind(q("src", ""), q("channel", ""))
                zlm.mark_dirty()
                self._ok({"ok": ok})
            elif name == "setActiveSource":
                channel, src = q("channel", ""), q("src", "")
                if not channel or not src:
                    self._err("channel/src required")
                else:
                    active = zlm.matrix.set_active(channel, src)
                    ch = zlm.channel_by_key(channel)
                    if ch and ch.is_running():
                        ch.restart()
                    zlm.mark_dirty()
                    self._ok({"active_source": active})
            elif name == "getScenes":
                import profiles
                customs = list(zlm.store.get(profiles.CUSTOM_SCENE_KEY, []) or [])
                cats = list(profiles.CATEGORIES)
                if customs and "自定义" not in cats:
                    cats.append("自定义")
                self._ok(OrderedDict([("categories", cats),
                                      ("scenes", profiles.all_scenes(customs))]))
            elif name == "getCustomScenes":
                import profiles
                self._ok(list(zlm.store.get(profiles.CUSTOM_SCENE_KEY, []) or []))
            elif name == "saveCustomScene":
                # 把当前通道配置保存为可复用的自定义场景（场景向导「自定义」）
                import profiles
                sid = q("id", "") or ("custom_%d" % int(time.time()))
                nm = q("name", "") or sid
                desc = q("desc", "") or "用户自定义场景"
                raw = q("cfg", "{}")
                try:
                    patch = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
                except Exception:
                    patch = {}
                keep = ("source", "outputs", "url", "camera_url", "brand", "ip", "user", "pwd",
                        "rtsp_port", "channel", "stream_type", "vdevice", "mic", "ndi_device",
                        "ndi_audio", "screen_mode", "screen_region", "window_title", "screen_audio",
                        "soundcard", "soundcard_mode",
                        "width", "height", "fps", "vbitrate", "vcodec", "quality", "enc_threads",
                        "seconds", "group", "port",
                        "unicast", "iface", "ttl", "rtmp_url", "srt_url", "ndi_name", "record_path")
                patch = {k: v for k, v in (patch or {}).items() if k in keep}
                customs = list(zlm.store.get(profiles.CUSTOM_SCENE_KEY, []) or [])
                sc = profiles.make_custom_scene(sid, nm, desc, patch)
                customs = [x for x in customs if x.get("id") != sid]
                customs.append(sc)
                zlm.store.set(profiles.CUSTOM_SCENE_KEY, customs)
                self._ok(sc)
            elif name == "delCustomScene":
                import profiles
                sid = q("id", "")
                customs = [x for x in (zlm.store.get(profiles.CUSTOM_SCENE_KEY, []) or [])
                           if x.get("id") != sid]
                zlm.store.set(profiles.CUSTOM_SCENE_KEY, customs)
                self._ok({"deleted": True, "id": sid})
            elif name == "applyScene":
                sid = q("scene", "")
                key = q("key") or (q("app", "live") + "/" + q("stream"))
                ch = zlm.channel_by_key(key)
                import profiles
                customs = list(zlm.store.get(profiles.CUSTOM_SCENE_KEY, []) or [])
                sc = profiles.get_scene(sid, customs)
                if not ch or not sc:
                    self._err("scene or channel not found")
                else:
                    try:
                        idx = int(q("index", "1") or 1)
                    except Exception:
                        idx = 1
                    cfg = profiles.apply_scene(sid, ch.cfg, idx, scene=sc)
                    ch.set_cfg(cfg, apply_now=str(q("restart", "")).lower()
                               in ("1", "true", "yes", "on"))
                    zlm.mark_dirty()
                    self._ok(ch.control_info())
            elif name == "failoverChannel":
                key = q("channel", "") or q("key", "")
                ch = zlm.channel_by_key(key)
                if not ch:
                    self._err("channel not found")
                else:
                    active = ch.failover()
                    zlm.mark_dirty()
                    self._ok({"active_source": active})
            else:
                self._err("unsupported api: " + name)
        except Exception as e:
            self._err("exception: " + str(e))

    def _channel_by_key(self, key):
        src = self.zlm.registry.get_by_key(key)
        return src.channel if src else None

    def _api_add_channel(self, q):
        zlm = self.zlm
        cfg = zlm.default_channel(len(zlm.channels) + 1)
        # 支持 JSON 批量字段
        for k in ("app", "stream", "name", "source", "url", "width", "height", "fps", "vbitrate",
                  "group", "port", "unicast", "outputs", "rtmp_url", "srt_url", "ndi_name",
                  "brand", "ip", "user", "pwd", "rtsp_port", "channel", "camera_url",
                  # v7.2：WEB 全功能配置台需要的采集/屏幕/编码字段（否则 WEB 选的采集卡被丢弃）
                  "vdevice", "mic", "ndi_device", "ndi_audio", "screen_mode", "screen_region",
                  "window_title", "screen_audio", "soundcard", "soundcard_mode",
                  "iface", "ttl", "record_path", "vcodec", "quality", "enc_threads",
                  "seconds", "stream_type", "use_ipc"):
            v = q(k, None)
            if v not in (None, ""):
                if k in ("width", "height", "fps", "vbitrate", "port", "rtsp_port",
                         "channel", "ttl", "seconds", "enc_threads"):
                    try:
                        v = int(v)
                    except Exception:
                        pass
                if k == "use_ipc" and isinstance(v, str):
                    v = v.lower() in ("1", "true", "yes", "on")
                if k == "outputs" and isinstance(v, str):
                    v = [x.strip() for x in v.split(",") if x.strip()]
                cfg[k] = v
        if q("source") == "url" and q("url"):
            cfg["source"] = "url"
        ok, err = zlm.add_channel(cfg, auto_start=True)
        if not ok:
            self._err(err)
        else:
            self._ok({"key": cfg.get("app", "live") + "/" + cfg.get("stream", "?"), "started": True})

    # ---------------------------------------------------------------- 拉流
    def _flv(self, path):
        parts = [p for p in path.split("/") if p]
        # /live/<stream>.flv
        stream = parts[-1][:-4] if parts else ""
        app = parts[-2] if len(parts) >= 2 else "live"
        src = self.zlm.registry.get(app, stream)
        if not src:
            self.send_error(404, "no such flv stream")
            return
        # v8.8：无需事先勾选 flv 输出，首次拉取时按需启动转封装
        ring = src.channel.ensure_flv()
        if not ring:
            self.send_error(404, "flv stream unavailable (channel not running)")
            return
        # 等待转封装出首帧（TS→FLV 首次需 analyzeduration，最多 8 秒）
        deadline = time.monotonic() + 8.0
        with ring.cv:
            while ring.total == 0 and time.monotonic() < deadline:
                ring.cv.wait(0.25)
                if ring.total == 0 and not src.channel.is_running():
                    break
            if ring.total == 0:
                self.send_error(503, "flv stream not ready")
                return
            ring.clients += 1
        self.send_response(200)
        self.send_header("Content-Type", "video/x-flv")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        reader = ring.reader()
        self.zlm.hook.emit("on_play", {"app": app, "stream": stream, "schema": "http-flv"})
        try:
            while src.channel.is_running():
                data = reader.read(5.0)
                if not data:
                    break
                self.wfile.write(data)
                self.wfile.flush()
        except Exception:
            pass
        finally:
            reader.alive = False
            with ring.cv:
                ring.clients = max(0, ring.clients - 1)

    def _ts(self, path):
        parts = [p for p in path.split("/") if p]
        stream = parts[-1][:-3] if parts else ""
        app = parts[-2] if len(parts) >= 2 else "live"
        src = self.zlm.registry.get(app, stream)
        if not src:
            self.send_error(404, "no such ts stream")
            return
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        q = src.channel.bus.subscribe()
        self.zlm.hook.emit("on_play", {"app": app, "stream": stream, "schema": "http-ts"})
        try:
            while src.channel.is_running():
                try:
                    pkt = q.get(timeout=5.0)
                except queue.Empty:
                    break
                if pkt is None:
                    break
                self.wfile.write(pkt)
                self.wfile.flush()
        except Exception:
            pass
        finally:
            src.channel.bus.unsubscribe(q)

    def _hls(self, path):
        # /live/<stream>/index.m3u8 或 /live/<stream>/<seg>.ts
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 3 and parts[0] == "live":
            app, stream = "live", parts[1]
            fname = parts[-1]
        else:
            self.send_error(404)
            return
        src = self.zlm.registry.get(app, stream)
        if not src:
            self.send_error(404, "no hls")
            return
        # v8.8：无需事先勾选 hls 输出，首次拉取时按需启动切片
        hdir = src.channel.ensure_hls()
        if not hdir:
            self.send_error(404, "hls unavailable (channel not running)")
            return
        # 安全：URL 里的反斜杠 ..\ 在 Windows 上会被 os.path.join 当作目录分隔符，
        # 可穿越出 hls 根目录读取本机任意文件（实测 /live/stream/..\..\..\windows\win.ini）。
        # 双重防护：先把分隔符归一为 / 再取 basename（丢弃任何路径成分），
        # 然后 normpath 校验解析结果必须仍在 hdir 目录内，否则一律 400。
        fname = os.path.basename(str(fname).replace("\\", "/"))
        # 严格白名单：HLS 分片只会是 index.m3u8 / indexN.ts 这类文件名，
        # 含 : \ / 或 .. 的一律拒绝，杜绝盘符/UNC/相对路径花招。
        if (not fname or fname in (".", "..") or ".." in fname or
                any(ch in fname for ch in (":", "\\", "/")) or
                not all(ch.isalnum() or ch in "._-" for ch in fname)):
            self.send_error(400, "bad hls segment")
            return
        root_abs = os.path.abspath(hdir)
        fp = os.path.abspath(os.path.join(root_abs, fname))
        try:
            inside = os.path.commonpath([root_abs, fp]) == root_abs
        except ValueError:            # 不同盘符等异常
            inside = False
        if not inside:
            self.send_error(400, "path traversal denied")
            return
        # HLS 首片要 2 秒 GOP + ffmpeg 预热，给最多 10 秒等待窗口
        deadline = time.monotonic() + 10.0
        while not os.path.isfile(fp) and time.monotonic() < deadline:
            if not src.channel.is_running():
                break
            time.sleep(0.25)
        if not os.path.isfile(fp):
            self.send_error(503, "hls not ready yet")
            return
        ctype = "application/vnd.apple.mpegurl" if fname.endswith(".m3u8") else "video/mp2t"
        try:
            data = open(fp, "rb").read()
        except Exception:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def _index_page(self):
        # 科技风数据大屏（WEB 管理端，与软件端同权限）
        base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
        candidates = [os.path.join(base, "web_dashboard.html"),
                      os.path.join(os.path.dirname(os.path.abspath(__file__)), "web_dashboard.html")]
        data = None
        for fp in candidates:
            try:
                if os.path.isfile(fp):
                    data = open(fp, "rb").read()
                    break
            except Exception:
                pass
        if data is None:
            # 模板缺失时的内置面板：直接走 REST API（getApiList），保证 WEB 管理页始终可用
            data = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI-VOX3 MediaServer · WEB 管理</title>
<style>
body{margin:0;background:#0a0e1a;color:#e2e8f0;font-family:"Microsoft YaHei UI",system-ui,sans-serif;padding:24px}
h1{font-size:22px;color:#22d3ee;margin:0 0 6px}
.sub{color:#94a3b8;font-size:13px;margin-bottom:18px}
.card{background:#111827;border:1px solid #1e293b;border-radius:10px;padding:16px;margin-bottom:16px}
h2{font-size:15px;color:#4ade80;margin:0 0 12px}
pre{background:#070b14;color:#22d3ee;padding:12px;border-radius:6px;white-space:pre-wrap;word-break:break-all;font-size:12px}
a{color:#22d3ee;text-decoration:none;display:block;padding:5px 0;border-bottom:1px solid #1e293b;font-family:Consolas,monospace;font-size:13px}
a:hover{color:#4ade80}
.kv{display:inline-block;margin-right:18px;color:#94a3b8;font-size:13px}
.kv b{color:#e2e8f0}
</style></head><body>
<h1>AI-VOX3 MediaServer · WEB 管理</h1>
<div class="sub">内置 REST API 面板 · 通过 getApiList 提供服务清单（web_dashboard.html 未随包发布）</div>
<div class="card"><h2>服务状态</h2><div id="status" class="sub">加载中…</div></div>
<div class="card"><h2>REST API 清单（getApiList）</h2><div id="apis">加载中…</div></div>
<div class="card"><h2>原始数据</h2><pre id="raw">加载中…</pre></div>
<script>
async function get(u){var r=await fetch(u);return await r.json();}
function esc(s){return String(s).replace(/[&<>]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;'}[c];});}
async function load(){
 try{
  var v=await get('/index/api/version');var d=v.data||v;
  document.getElementById('status').innerHTML=
   '<span class="kv">版本 <b>'+esc(d.version||'-')+'</b></span>'+
   '<span class="kv">服务 <b>'+esc(d.server||'-')+'</b></span>';
 }catch(e){document.getElementById('status').textContent='版本接口不可用: '+e;}
 try{
  var a=await get('/index/api/getApiList');var list=(a&&a.data)||a||[];
  document.getElementById('apis').innerHTML=list.map(function(x){return '<a href="'+esc(x)+'">'+esc(x)+'</a>';}).join('');
  document.getElementById('raw').textContent=JSON.stringify(a,null,2);
 }catch(e){document.getElementById('apis').textContent='getApiList 不可用: '+e;}
}
load();
</script></body></html>""".encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass


# ============================================================================ 顶层服务器
class MediaServer:
    API_LIST = [
        '/index/api/getApiList', '/index/api/version', '/index/api/getServerConfig', '/index/api/getDashboard',
        '/index/api/getHookEvents', '/index/api/getMediaList', '/index/api/getStatistic', '/index/api/getStreamUrl',
        '/index/api/isMediaOnline', '/index/api/getMediaInfo', '/index/api/addChannel', '/index/api/delChannel',
        '/index/api/getSnapshot', '/index/api/startChannel', '/index/api/stopChannel', '/index/api/restartChannel', '/index/api/getChannelList',
        '/index/api/getChannelInfo', '/index/api/getChannelConfig', '/index/api/enableChannel', '/index/api/setAutostart',
        '/index/api/setChannelConfig', '/index/api/getAddressBook', '/index/api/getSourceList', '/index/api/getSourceInfo',
        '/index/api/addSource', '/index/api/delSource', '/index/api/updateSource', '/index/api/probeSource',
        '/index/api/probeAllSources', '/index/api/getRouteMatrix', '/index/api/bindSource', '/index/api/unbindSource',
        '/index/api/setActiveSource', '/index/api/failoverChannel', '/index/api/saveConfig', '/index/api/loadConfig',
        '/index/api/getScenes', '/index/api/getCustomScenes', '/index/api/saveCustomScene', '/index/api/delCustomScene',
        '/index/api/applyScene',         '/index/api/getMonitorList', '/index/api/getWindowList',
        '/index/api/getAudioDevices',
        '/index/api/getCacheInfo', '/index/api/cleanCache',
        '/index/api/setCacheConfig', '/index/api/getCacheConfig',
    ]

    def __init__(self, http_port=8080, on_log=None, on_event=None, hook_post_url="",
                 hls_root=None):
        self.http_port = int(http_port)
        self.on_log = on_log or (lambda s: print(s))
        self.registry = StreamRegistry()
        self.channels = []               # list[MediaChannel]
        self.hook = WebHookBus(on_event=on_event, post_url=hook_post_url)
        self.hls_root = hls_root or os.path.join(os.environ.get("TEMP", "."), "zlm_hls")
        os.makedirs(self.hls_root, exist_ok=True)
        self.api = None
        self.api_thread = None
        self._lock = threading.RLock()
        self.start_time = time.time()
        self.history = []                 # [(timestamp, total_bytes_speed), ...]
        self._hist_stop = threading.Event()
        threading.Thread(target=self._history_loop, daemon=True).start()
        # ---- v6：配置自动保存 / 协议预设库 ----
        import profiles
        self.store = profiles.ConfigStore()
        self.profile_lib = profiles.ProfileLibrary()
        self._dirty = False
        # ---- v7：来源池 + 转发矩阵（来源为一等实体，矩阵描述多对多路由）----
        self.sources = SourcePool(ffmpeg=(find_ffmpeg() or ""), on_log=self.log)
        self.matrix = RouteMatrix(self)
        self.sources.matrix = self.matrix      # 供来源 refs 推导
        # v7.6：局域网发现服务（组播通告 + 单播 probe 应答 + HTTP 地址簿）
        self.discovery = LD.DiscoveryService(self, on_log=self.log)
        # v11：缓存管理器（HLS/录制/日志/临时/拉流录制 定时+容量双触发清理）
        stored = {}
        try:
            stored = dict(self.store.get("cache_config", {}) or {})
        except Exception:
            pass
        self.cache = CacheManager(hls_root=self.hls_root, cfg=stored, on_log=self.log)
        self.cache._persist_cb = self._persist_cache_cfg
        self.cache.start()

    def log(self, s):
        self.on_log(s)

    # ---------------------------------------------------------------- v11 缓存配置持久化
    def _persist_cache_cfg(self, cfg):
        """CacheManager 配置变更回调：写入 store 并防抖落盘。"""
        try:
            self.store.set("cache_config", dict(cfg))
            self.store.flush()
        except Exception as e:
            self.log("[缓存] 配置落盘失败: %s" % e)

    # ---------------------------------------------------------------- v6 配置持久化
    def mark_dirty(self):
        """任何配置变更调用，防抖自动落盘。v7 额外持久化 sources / matrix。"""
        self._dirty = True
        if self.store.get("auto_save", True):
            try:
                self.store.update({"http_port": self.http_port,
                                   "hook_url": self.hook.post_url,
                                   "channels": [c.cfg for c in self.channels],
                                   "sources": self.sources.dump(),
                                   "matrix": self.matrix.dump()})
            except Exception:
                pass

    def save_state(self):
        try:
            self.store.update({"http_port": self.http_port,
                               "hook_url": self.hook.post_url,
                               "channels": [c.cfg for c in self.channels],
                               "sources": self.sources.dump(),
                               "matrix": self.matrix.dump()}, autosave=False)
            self._dirty = False
            return self.store.flush()
        except Exception:
            return False

    def load_state(self):
        d = self.store.load()
        self.http_port = int(d.get("http_port", self.http_port) or self.http_port)
        self.hook.post_url = d.get("hook_url", "") or ""
        # v11：恢复缓存清理配置（旧配置无此键 -> 保持默认）
        try:
            if hasattr(self, "cache"):
                self.cache.configure(d.get("cache_config", {}) or {}, persist=False)
        except Exception:
            pass
        cfgs = d.get("channels", []) or []
        # v10.2 一次性迁移：v7.4~v10.1 的默认输出是「8 种全选」，很多通道的
        # outputs 从来没被手动改过，但客观上等于每通道常驻 5~6 个 ffmpeg。
        # 只对「恰好等于旧默认集合」的通道回落到新默认（组播+单播），
        # 用户自定义过的输出组合一律原样保留。
        old_default = set(profiles.ALL_OUTPUTS)
        migrated = 0
        for cfg in cfgs:
            outs = cfg.get("outputs")
            if isinstance(outs, (list, tuple)) and set(outs) == old_default:
                cfg["outputs"] = list(profiles.DEFAULT_OUTPUTS)
                migrated += 1
        self.sources.load(d.get("sources", []) or [])
        self.matrix.load(d.get("matrix", []) or [])
        self.stop_all()
        for ch in list(self.channels):
            ch.close_service()
        with self._lock:
            self.channels = []
            self.registry = StreamRegistry()
        for cfg in cfgs:
            self.add_channel(dict(cfg), auto_start=False)
        if migrated:
            self.log("[配置] %d 个通道使用旧默认输出（8 种全开），已改为组播+单播；"
                     "FLV/HLS 首次拉流自动启动，需要常驻请在通道里重新勾选" % migrated)
        for ch in self.channels:
            if ch.service_port and ch.cfg.get("service_autostart"):
                ch.open_service(ch.service_port)
            if ch.autostart or (d.get("auto_start_channels") and ch.enabled):
                ch.start()
        self.log("[配置] 已恢复 %d 个通道" % len(cfgs))
        return True

    def _history_loop(self):
        while not self._hist_stop.wait(1.0):
            try:
                sp = sum(s.info(self.http_ip()).get("bytesSpeed", 0) for s in self.registry.values())
                self.history.append((_now(), sp))
                if len(self.history) > 120:
                    self.history.pop(0)
            except Exception:
                pass

    def http_ip(self):
        return auto_iface_ip() or "127.0.0.1"

    # ---------------------------------------------------------------- v7 来源 / 级联
    def add_source(self, cfg):
        """注册来源（走 hook + 自动保存），返回 (id, err)。"""
        sid, err = self.sources.add(cfg)
        if sid:
            self.hook.emit("on_stream_changed", {"source": sid, "regist": True})
            self.mark_dirty()
        return sid, err

    def del_source(self, sid):
        """删除来源，联动清理矩阵绑定边（走 hook + 自动保存）。"""
        ok = self.sources.remove(sid)
        if ok:
            self.matrix.remove_source_edges(sid)
            self.hook.emit("on_stream_changed", {"source": sid, "regist": False})
            self.mark_dirty()
        return ok

    def restart_channels_of_source(self, sid):
        """v7.7：来源被编辑后，重启正在使用该来源的运行中通道，使修改立即生效。
        返回重启的通道 key 列表（未运行 / 未引用的通道不动）。"""
        restarted = []
        for ch in list(self.registry.values()):
            try:
                if (ch.cfg.get("active_source") or "").strip() != sid:
                    continue
                if getattr(ch, "state", "") not in ("running", "retrying"):
                    continue
                key = "%s/%s" % (ch.cfg.get("app", "live"), ch.cfg.get("stream", "?"))
                ch.stop(manual=False)
                ch.start()
                restarted.append(key)
            except Exception as e:
                self.log("[来源] 重启通道失败 %s: %s" % (sid, e))
        return restarted

    def relay_chains(self):
        """级联链列表：每条链由「来源 → 通道 →(relay_from)→ 下游通道 → 输出」节点组成。"""
        chans = OrderedDict()
        for ch in self.channels:
            key = "%s/%s" % (ch.cfg.get("app", "live"), ch.cfg.get("stream", "?"))
            chans[key] = ch

        def chain_of(key, seen):
            ch = chans.get(key)
            if not ch or key in seen:
                return []
            seen = set(seen)
            seen.add(key)
            rf = (ch.cfg.get("relay_from") or "").strip()
            head = []
            if rf:
                if "://" in rf:
                    head = [{"type": "url", "id": rf}]
                elif rf in chans:
                    head = chain_of(rf, seen)
                else:
                    head = [{"type": "upstream", "id": rf}]
            node = {"type": "channel", "id": key,
                    "active_source": ch.cfg.get("active_source", "") or "",
                    "relay_from": rf,
                    "outputs": list(ch.cfg.get("outputs", []) or [])}
            return head + [node]

        result = []
        for key, ch in chans.items():
            rf = (ch.cfg.get("relay_from") or "").strip()
            if rf or ch.cfg.get("active_source"):
                c = chain_of(key, set())
                if c:
                    result.append({"channel": key, "depth": len(c), "chain": c})
        return result

    # ---------------------------------------------------------------- 通道管理
    def default_channel(self, index=1, ffmpeg=""):
        import profiles
        c = {
            "app": "live", "stream": "ch%d" % index, "name": "通道 %d" % index,
            "index": index, "enabled": True, "autostart": False, "watchdog": True,
            "service_port": 0, "service_autostart": False, "scene": "verify",
            "scene_name": "1kHz 测试发流 → 组播+单播",
            "ffmpeg": ffmpeg or (find_ffmpeg() or ""),
            # v10.2：默认组播+单播（零额外进程）。FLV/HLS 首次拉流按需启动，
            # RTMP/SRT 需地址、NDI 需 Runtime、录制需路径，避免默认就拉起一堆 ffmpeg。
            "source": "test", "outputs": list(profiles.DEFAULT_OUTPUTS),
            "group": "239.255.%d.%d" % (43, 100 + index), "port": 6000 + index,
            "unicast": "127.0.0.1:%d" % (6100 + index),
            "iface": auto_iface_ip(), "ttl": 1,
            "camera": "（无）", "mic": "（无）", "vdevice": "（无）",
            "screen_mode": "desktop", "window_title": "", "screen_region": "0,0,1280,720",
            "screen_audio": "none",
            # v10：声卡采集/共用（soundcard=dshow 设备名；mode=off/mix/only/auto）
            "soundcard": "", "soundcard_mode": "off",
            "brand": "hikvision", "ip": "", "user": "admin", "pwd": "",
            "rtsp_port": 554, "channel": index, "stream_type": "main", "use_ipc": False,
            "camera_url": "", "ndi_device": "（无）", "ndi_audio": "",
            "url": "", "width": 1280, "height": 720, "fps": 25, "vbitrate": 2000,
            "vcodec": "libx264", "quality": "balanced", "enc_threads": 2, "seconds": 0,
            "rtmp_url": "", "srt_url": "", "ndi_name": "AI-VOX3-CH%d" % index,
            "record_path": "", "realtime": True,
            # v7：来源绑定 / 主备 / 级联（旧配置缺这些字段时完全回退 v6 行为）
            "sources": [], "active_source": "", "failover": True, "relay_from": "",
        }
        return c

    def add_channel(self, cfg, auto_start=False):
        with self._lock:
            app = cfg.get("app", "live")
            stream = cfg.get("stream", "ch%d" % (len(self.channels) + 1))
            cfg = dict(cfg)
            cfg["app"], cfg["stream"] = app, stream
            # v10.2：配置文件里存的是「保存时那台机器」的 ffmpeg 绝对路径。
            # 配置被复制到另一台机器 / 原机器重装后，这条路径必然失效，
            # 表现为通道启动报「ffmpeg 未找到」。这里统一回落到本机探测结果。
            ff = str(cfg.get("ffmpeg") or "").strip()
            if (not ff) or (not os.path.isfile(ff)):
                cfg["ffmpeg"] = find_ffmpeg() or ""
            if self.registry.get(app, stream):
                return False, "stream already exists: %s/%s" % (app, stream)
            ch = MediaChannel(self, cfg)
            src = StreamSource(app, stream, ch)
            self.channels.append(ch)
            self.registry.add(src)
        if auto_start:
            ch.start()
        self.hook.emit("on_stream_changed", {"app": app, "stream": stream, "regist": True})
        self.mark_dirty()
        return True, ""

    def del_channel(self, key):
        with self._lock:
            src = self.registry.get_by_key(key)
            if not src:
                return False
            src.channel.stop()
            self.registry.remove(src.app, src.stream)
            if src.channel in self.channels:
                self.channels.remove(src.channel)
        self.hook.emit("on_stream_changed", {"app": src.app, "stream": src.stream, "regist": False})
        self.mark_dirty()
        return True

    def start_all(self):
        for ch in self.channels:
            if ch.enabled and not ch.is_running():
                ch.start()
        self.mark_dirty()

    def stop_all(self):
        for ch in self.channels:
            ch.stop()
        self.mark_dirty()

    def restart_all(self):
        for ch in self.channels:
            if ch.enabled:
                ch.restart()
        self.mark_dirty()

    def channel_by_index(self, i):
        return self.channels[i] if 0 <= i < len(self.channels) else None

    def channel_by_key(self, key):
        for ch in self.channels:
            if "%s/%s" % (ch.cfg.get("app", "live"), ch.cfg.get("stream", "?")) == key:
                return ch
        return None

    # ---------------------------------------------------------------- 抓帧（统一入口）
    def _snap_url(self, ch, src):
        """按输出配置挑一条本机可拉取的地址；优先 HTTP-FLV，其次 HTTP-TS/HLS。"""
        # 本机自拉一律走回环地址，不受多网卡 / VPN 虚拟网卡影响
        urls = src.urls("127.0.0.1") if src else {}
        outs = (ch.cfg.get("outputs", []) if ch else []) or []
        candidates = (["http-flv"] if ("flv" in outs or "both" in outs) else []) \
                     + ["http-ts"] + (["hls"] if "hls" in outs else [])
        return next((urls[k] for k in candidates if urls.get(k)), "")

    def snapshot_png(self, key, width=320, height=180):
        """取一帧 PNG（带 TTL 缓存 + 单飞）。

        桌面矩阵、WEB 矩阵、通用播放器统一走这里：同通道同尺寸在 SNAP_CACHE_TTL
        内复用同一张图，并发请求合并成一次 ffmpeg 调用。失败抛 RuntimeError，
        消息可直接展示给用户。慢请求最多等一个 TTL 周期，不会无限堆积。
        """
        ch = self.channel_by_key(key)
        if not ch:
            raise RuntimeError("通道不存在")
        if not ch.is_running():
            raise RuntimeError("通道未运行")
        src = self.registry.get(ch.cfg.get("app", "live"), ch.cfg.get("stream", "?"))
        url = self._snap_url(ch, src)
        if not url:
            raise RuntimeError("无可用取流地址")
        ff = find_ffmpeg()
        if not ff:
            raise RuntimeError("未找到 ffmpeg")
        try:
            w = max(64, min(1280, int(width or 320)))
            h = max(48, min(720, int(height or 180)))
        except Exception:
            w, h = 320, 180
        ck = (key, w, h)
        now = time.time()
        with _snap_lock:
            hit = _snap_cache.get(ck)
            if hit and now - hit[0] <= SNAP_CACHE_TTL:
                return hit[1]
            ev = _snap_inflight.get(ck)
            owner = ev is None
            if owner:
                ev = threading.Event()
                _snap_inflight[ck] = ev
        if not owner:
            # 已有同参数的抓帧在进行：等它出结果，直接复用，不再起新进程
            ev.wait(timeout=SNAP_CACHE_TTL + 3.0)
            with _snap_lock:
                hit = _snap_cache.get(ck)
                err = _snap_err.get(ck)
            if hit:
                return hit[1]
            if err and time.time() - err[0] <= 3.0:
                raise RuntimeError(err[1])   # 把同批请求的真实失败原因透出去
            raise RuntimeError("抓帧超时，请稍后重试")
        try:
            if not _SNAP_GATE.acquire(blocking=False):
                raise RuntimeError("抓帧繁忙（并发已达上限 %d），请稍后重试" % SNAP_MAX_PARALLEL)
            try:
                vf = ("scale=%d:%d:force_original_aspect_ratio=decrease,"
                      "pad=%d:%d:(ow-iw)/2:(oh-ih)/2" % (w, h, w, h))
                cmd = [ff, "-hide_banner", "-loglevel", "error", "-fflags", "nobuffer",
                       "-flags", "low_delay", "-probesize", "32768",
                       "-analyzeduration", "0", "-threads", "1",
                       "-i", str(url), "-frames:v", "1",
                       "-vf", vf, "-f", "image2pipe", "-vcodec", "png", "pipe:1"]
                kw = {"stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL, "timeout": 6}
                if os.name == "nt":
                    kw["creationflags"] = CREATE_NO_WINDOW
                p = subprocess.run(cmd, **kw)
                data = p.stdout or b""
                if p.returncode != 0 or not data.startswith(b"\x89PNG"):
                    raise RuntimeError("抓帧失败（取流无画面，请确认通道在出流）")
            finally:
                _SNAP_GATE.release()
            with _snap_lock:
                _snap_cache[ck] = (time.time(), data)
                _snap_err.pop(ck, None)
                # 控制缓存规模：超过 64 条就丢最旧的
                if len(_snap_cache) > 64:
                    for k in sorted(_snap_cache, key=lambda x: _snap_cache[x][0])[:16]:
                        _snap_cache.pop(k, None)
            return data
        except Exception as e:
            with _snap_lock:
                _snap_err[ck] = (time.time(), str(e) or "抓帧失败")
            raise
        finally:
            with _snap_lock:
                if _snap_inflight.get(ck) is ev:
                    _snap_inflight.pop(ck, None)
            ev.set()

    # ---------------------------------------------------------------- HTTP 服务
    def start_http(self):
        if self.api:
            return True
        try:
            self.api = ApiServer(("0.0.0.0", self.http_port), self)
        except Exception as e:
            self.log("[HTTP] 端口 %d 占用: %s" % (self.http_port, e))
            return False
        self.api_thread = threading.Thread(target=self.api.serve_forever, daemon=True)
        self.api_thread.start()
        self.log("[HTTP] REST API + 拉流监听 0.0.0.0:%d" % self.http_port)
        self.log("[Web] 管理页 http://127.0.0.1:%d/index/" % self.http_port)
        self.discovery.start()
        self.hook.emit("on_server_start", {"http_port": self.http_port, "version": VERSION})
        return True

    def discovery_payload(self):
        """给控制台 / WEB 大屏用的发现信息（含本机地址与已发现的同网服务器）。"""
        return self.discovery.payload()

    def stop_http(self):
        self.discovery.stop()
        try:
            if hasattr(self, "cache"):
                self.cache.stop()
        except Exception:
            pass
        if self.api:
            try:
                self.api.shutdown()
                self.api.server_close()
            except Exception:
                pass
            self.api = None

    def config_view(self):
        return OrderedDict([
            ("http.port", str(self.http_port)),
            ("version", VERSION),
            ("api.secret", ""),
            ("channels", str(len(self.channels))),
            ("streams", str(self.registry.count())),
            ("hls.rootPath", self.hls_root),
            ("server.arch", "single-server/multi-channel"),
            ("server.engines", "SRS+ZLMediaKit"),
        ])

    def statistic(self):
        streams = [s.info() for s in self.registry.values()]
        total_reader = sum(s.get("totalReaderCount", 0) for s in streams)
        total_speed = sum(s.get("bytesSpeed", 0) for s in streams)
        return OrderedDict([
            ("streams", len(streams)),
            ("running", sum(1 for s in streams if s.get("running"))),
            ("totalReaderCount", total_reader),
            ("bytesSpeed", total_speed),
            ("hooks", len(self.hook.history)),
            ("ffmpegProcs", ffmpeg_proc_count()),
        ])

    def dashboard(self):
        """大屏统一数据源：总量、运行、带宽、观众、协议分布、流明细、速率历史。
        WEB 与软件两个管理端共用本接口，保证同权限同数据。"""
        ip = self.http_ip()
        infos = [s.info(ip) for s in self.registry.values()]
        running = sum(1 for s in infos if s.get("running"))
        readers = sum(s.get("totalReaderCount", 0) for s in infos)
        speed = sum(s.get("bytesSpeed", 0) for s in infos)
        # 协议分布：统计所有通道启用的输出协议
        proto = OrderedDict((k, 0) for k in
                            ["组播", "单播", "HTTP-FLV", "HLS", "RTMP", "SRT", "NDI", "录制"])
        for ch in self.channels:
            outs = ch.cfg.get("outputs", [])
            if "multicast" in outs:
                proto["组播"] += 1
            if "unicast" in outs:
                proto["单播"] += 1
            if "flv" in outs:
                proto["HTTP-FLV"] += 1
            if "hls" in outs:
                proto["HLS"] += 1
            if "rtmp" in outs:
                proto["RTMP"] += 1
            if "srt" in outs:
                proto["SRT"] += 1
            if "ndi" in outs:
                proto["NDI"] += 1
            if "record" in outs:
                proto["录制"] += 1
        sources = OrderedDict()
        for ch in self.channels:
            s = ch.cfg.get("source", "test")
            sources[s] = sources.get(s, 0) + 1
        streams = []
        for s in infos:
            streams.append({
                "key": s["app"] + "/" + s["stream"],
                "app": s["app"], "stream": s["stream"],
                "running": s.get("running", False),
                "source": s.get("originTypeStr", "unknown"),
                "speed": s.get("bytesSpeed", 0),
                "readers": s.get("totalReaderCount", 0),
                "alive": s.get("aliveSecond", 0),
                "fps": (s.get("tracks") or [{}])[0].get("fps", 0),
                "resolution": "%dx%d" % ((s.get("tracks") or [{}])[0].get("width", 0),
                                         (s.get("tracks") or [{}])[0].get("height", 0)),
            })
        # ---- v7.1：来源池 / 矩阵 / 级联 / 主备 统计（WEB 与软件大屏同源）----
        pool = getattr(self, "sources", None)
        matrix = getattr(self, "matrix", None)
        source_count = len(pool.to_list()) if pool is not None else 0
        source_online = sum(1 for s in (pool.to_list() if pool is not None else [])
                            if s.get("health") == "online")
        mx = matrix.matrix() if matrix is not None else {}
        edges = mx.get("edges", []) if isinstance(mx, dict) else []
        edge_count = len(edges)
        primary_count = sum(1 for e in edges
                            if (e.get("role") or "primary") == "primary")
        backup_count = edge_count - primary_count
        channel_count = len(mx.get("channels", [])) if isinstance(mx, dict) else len(self.channels)
        # 本类无 get_relay_chains()：原写法恒取 [] 导致该字段永远是 0
        relay_count = sum(1 for ch in self.channels
                          if str(ch.cfg.get("relay_from") or "").strip())
        avg_readers = round(readers / len(self.channels), 1) if self.channels else 0
        mbps = round(speed * 8.0 / 1048576.0, 2)
        # v7.6：大屏同源展示「局域网发现 + 接收端可直填的地址」
        try:
            _dp = self.discovery.payload()
            lan = OrderedDict([
                ("enabled", bool(self.discovery.sock)),
                ("group", LD.DISCOVERY_GROUP),
                ("port", LD.DISCOVERY_PORT),
                ("ip", _dp.get("ip", ip)),
                ("http_port", _dp.get("http_port", self.http_port)),
                ("peer_count", len(_dp.get("peers", []))),
                ("peers", _dp.get("peers", [])),
                ("channels", _dp.get("channels", [])),
            ])
        except Exception:
            lan = OrderedDict([("enabled", False), ("group", LD.DISCOVERY_GROUP),
                               ("port", LD.DISCOVERY_PORT), ("ip", ip),
                               ("http_port", self.http_port), ("peer_count", 0),
                               ("peers", []), ("channels", [])])
        return OrderedDict([
            ("server", "AI-VOX3 MediaServer"),
            ("version", VERSION),
            ("uptime", int(time.time() - self.start_time)),
            ("ip", ip),
            ("streams_total", len(self.channels)),
            ("streams_running", running),
            ("readers", readers),
            ("bytes_speed", speed),
            ("bytes_speed_mbps", mbps),
            ("ffmpeg_procs", ffmpeg_proc_count()),
            ("avg_readers", avg_readers),
            ("hooks", len(self.hook.history)),
            ("protocols", list(proto.items())),
            ("sources", list(sources.items())),
            ("streams", streams),
            ("history", list(self.history)),
            ("api", list(self.API_LIST)),
            # v7.1 新统计
            ("source_count", source_count),
            ("source_online", source_online),
            ("matrix_edges", edge_count),
            ("matrix_primary", primary_count),
            ("matrix_backup", backup_count),
            ("matrix_channels", channel_count),
            ("relay_chains", relay_count),
            # v7.6 局域网发现（软件端 / WEB 大屏共用）
            ("lan", lan),
        ])

    def save_config(self, path):
        data = [ch.cfg for ch in self.channels]
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"http_port": self.http_port, "channels": data,
                           "sources": self.sources.dump(),
                           "matrix": self.matrix.dump()}, f,
                          ensure_ascii=False, indent=2)
            return True
        except Exception:
            return False

    def load_config(self, path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return False
        self.stop_all()
        self.sources.load(data.get("sources", []) or [])
        self.matrix.load(data.get("matrix", []) or [])
        with self._lock:
            self.channels = []
            self.registry = StreamRegistry()
        for cfg in data.get("channels", []):
            self.add_channel(cfg, auto_start=False)
        if data.get("http_port"):
            self.http_port = int(data["http_port"])
        return True


# ============================================================================ CLI
def run_cli(argv=None):
    import argparse
    p = argparse.ArgumentParser(description="AI-VOX3 MediaServer v5（单一服务器·多通道）")
    p.add_argument("--port", type=int, default=8080, help="HTTP API/拉流端口")
    p.add_argument("--stream", default="ch1", help="流ID")
    p.add_argument("--source", default="test", help="test/capture/screen/camera/ndi/url")
    p.add_argument("--outputs", default="multicast,flv", help="逗号分隔输出协议")
    p.add_argument("--group", default="239.255.43.100")
    p.add_argument("--udp-port", type=int, default=6001)
    p.add_argument("--unicast", default="")
    p.add_argument("--url", default="")
    p.add_argument("--width", type=int, default=1280)
    p.add_argument("--height", type=int, default=720)
    p.add_argument("--fps", type=int, default=25)
    p.add_argument("--bitrate", type=int, default=2000)
    p.add_argument("--seconds", type=int, default=0)
    p.add_argument("--hook-url", default="", help="WebHook POST 基地址")
    a = p.parse_args(argv)
    srv = MediaServer(http_port=a.port, hook_post_url=a.hook_url,
                      on_log=lambda s: print(s))
    cfg = srv.default_channel(1)
    cfg.update(source=a.source, outputs=[x.strip() for x in a.outputs.split(",") if x.strip()],
               group=a.group, port=a.udp_port, unicast=a.unicast or cfg["unicast"],
               url=a.url, width=a.width, height=a.height, fps=a.fps,
               vbitrate=a.bitrate, seconds=a.seconds, stream=a.stream)
    srv.start_http()
    srv.add_channel(cfg, auto_start=True)
    print("拉流地址:")
    src = srv.registry.get("live", a.stream)
    for k, v in src.urls(srv.http_ip()).items():
        print("  %-12s %s" % (k, v))
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.stop_all()
        srv.stop_http()
    return 0


if __name__ == "__main__":
    sys.exit(run_cli())
