#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ndi_bridge.py —— NDI 通用推/拉流桥接（ctypes 直调 NDI SDK，无需第三方包）

依赖：安装 NDI Runtime / NDI 6 Tools（提供 Processing.NDI.Lib.x64.dll）。
本机实测路径：C:/Program Files/NDI/NDI 6 Tools/Runtime/Processing.NDI.Lib.x64.dll

能力：
  NdiSender  把 RGB24/BGRX 视频帧 + PCM 音频帧作为 NDI 源发出，
             OBS(obs-ndi)/vMix/NDI Studio Monitor 等可直接发现。
  NdiFinder  发现网络上/本机所有 NDI 源（列出名字供 GUI 选择）。
  NdiReceiver 连接一个 NDI 源，取回视频帧(BGRX/UYVY)与音频帧，
             交给 ffmpeg 编码或 ffplay 播放。

NDI SDK 结构体按 C 头文件 Processing.NDI.Lib.h 定义，字段顺序/对齐必须一致。
"""
import ctypes
import ctypes.wintypes as wt
import glob
import os
import threading
import time

# ---------------------------------------------------------------- DLL 定位
_DLL_CANDIDATES = [
    r"C:\Program Files\NDI\NDI 6 Tools\Runtime\Processing.NDI.Lib.x64.dll",
    r"C:\Program Files\NDI\NDI 5 Tools\Runtime\Processing.NDI.Lib.x64.dll",
    r"C:\Program Files\NewTek\NDI 4 Tools\Runtime\Processing.NDI.Lib.x64.dll",
    r"C:\Program Files\NDI\NDI 6 SDK\v6\bin\x64\Processing.NDI.Lib.x64.dll",
]
_dll = None
_dll_path = None


def find_ndi_dll():
    """查找 NDI SDK DLL，返回路径或 None。"""
    paths = list(_DLL_CANDIDATES)
    for base in [r"C:\Program Files\NDI", r"C:\Program Files\NewTek"]:
        paths += glob.glob(base + r"\**\Processing.NDI.Lib.x64.dll", recursive=True)
    seen = set()
    for p in paths:
        lp = p.lower()
        if lp in seen:
            continue
        seen.add(lp)
        if os.path.isfile(p):
            return p
    return None


def load_dll(path=None):
    """加载 NDI DLL 并初始化运行时。返回 ctypes.WinDLL 或 None。"""
    global _dll, _dll_path
    if _dll is not None:
        return _dll
    p = path or find_ndi_dll()
    if not p:
        return None
    try:
        d = ctypes.WinDLL(p)
        if hasattr(d, "NDIlib_initialize"):
            d.NDIlib_initialize.restype = ctypes.c_bool
            if not d.NDIlib_initialize():
                return None
        _dll = d
        _dll_path = p
        return d
    except Exception:
        return None


def ndi_version():
    d = load_dll()
    if not d or not hasattr(d, "NDIlib_version"):
        return ""
    try:
        d.NDIlib_version.restype = ctypes.c_char_p
        return (d.NDIlib_version() or b"").decode("utf-8", "replace")
    except Exception:
        return ""


# ---------------------------------------------------------------- SDK 常量
# NDIlib_FourCC_video_type_e
FOURCC_UYVY = 0
FOURCC_UYVA = 1
FOURCC_P216 = 2
FOURCC_PA16 = 3
FOURCC_YV12 = 4
FOURCC_I420 = 5
FOURCC_NV12 = 6
FOURCC_BGRX = 7
FOURCC_BGRA = 8
FOURCC_RGBX = 9
FOURCC_RGBA = 10
FOURCC_BGR0 = 11
FOURCC_RGB0 = 12

# NDIlib_frame_format_type_e
FRAME_PROGRESSIVE = 0
FRAME_INTERLACED = 1

# NDIlib_audio_frame_v3 FourCC: 16bit interleaved
FOURCC_AUDIO_16BIT = 0  # NDIlib_FourCC_audio_type_FLTP is 1; 0 = interleaved 16-bit


# ---------------------------------------------------------------- 结构体
class SrcT(ctypes.Structure):
    """NDIlib_source_t"""
    _fields_ = [("p_ndi_name", ctypes.c_char_p),
                ("p_url_address", ctypes.c_char_p)]


class SendCreateT(ctypes.Structure):
    """NDIlib_send_create_t"""
    _fields_ = [("p_ndi_name", ctypes.c_char_p),
                ("p_groups", ctypes.c_char_p),
                ("clock_video", ctypes.c_bool),
                ("clock_audio", ctypes.c_bool)]


class VideoFrameV2(ctypes.Structure):
    """NDIlib_video_frame_v2_t"""
    _fields_ = [("xres", ctypes.c_int),
                ("yres", ctypes.c_int),
                ("FourCC", ctypes.c_int),
                ("frame_rate_N", ctypes.c_float),
                ("frame_rate_D", ctypes.c_float),
                ("picture_aspect_ratio", ctypes.c_float),
                ("frame_format_type", ctypes.c_int),
                ("timecode", ctypes.c_int64),
                ("p_data", ctypes.POINTER(ctypes.c_uint8)),
                ("line_stride_in_bytes", ctypes.c_int),
                ("p_metadata", ctypes.c_char_p),
                ("timestamp", ctypes.c_int64)]


class AudioFrameV3(ctypes.Structure):
    """NDIlib_audio_frame_v3_t"""
    _fields_ = [("sample_rate", ctypes.c_int),
                ("no_channels", ctypes.c_int),
                ("no_samples", ctypes.c_int),
                ("timecode", ctypes.c_int64),
                ("FourCC", ctypes.c_int),
                ("p_data", ctypes.POINTER(ctypes.c_uint8)),
                ("channel_stride_in_bytes", ctypes.c_int),
                ("p_metadata", ctypes.c_char_p),
                ("timestamp", ctypes.c_int64)]


class FindCreateT(ctypes.Structure):
    """NDIlib_find_create_t"""
    _fields_ = [("show_local_sources", ctypes.c_bool),
                ("p_groups", ctypes.c_char_p),
                ("p_extra_ips", ctypes.c_char_p)]


class RecvCreateV3(ctypes.Structure):
    """NDIlib_recv_create_v3_t"""
    _fields_ = [("source_to_connect_to", SrcT),
                ("color_format", ctypes.c_int),
                ("bandwidth", ctypes.c_int),
                ("allow_video_fields", ctypes.c_bool),
                ("p_ndi_recv_name", ctypes.c_char_p)]


class VideoFrameV2Recv(ctypes.Structure):
    """用于接收的帧结构（复用定义）"""
    _fields_ = VideoFrameV2._fields_


class AudioFrameV2Recv(ctypes.Structure):
    _fields_ = [("sample_rate", ctypes.c_int),
                ("no_channels", ctypes.c_int),
                ("no_samples", ctypes.c_int),
                ("timecode", ctypes.c_int64),
                ("p_data", ctypes.POINTER(ctypes.c_float)),
                ("p_metadata", ctypes.c_char_p),
                ("timestamp", ctypes.c_int64)]


def _buf_from_bytes(data):
    """创建保持引用的 uint8 缓冲区，返回 (ctypes数组, 引用holder)。"""
    buf = (ctypes.c_uint8 * len(data)).from_buffer_copy(data)
    return buf


# ---------------------------------------------------------------- NDI 发送器
class NdiSender:
    """把一个 NDI 源发出去：feed_video(BGRX/RGB24 bytes) + feed_audio(PCM s16le)。"""

    def __init__(self, name, width, height, fps=25, groups="", on_log=None,
                 clock_video=True, clock_audio=True):
        self.d = load_dll()
        if not self.d:
            raise RuntimeError("未找到 NDI Runtime DLL，请先安装 NDI Runtime / NDI 6 Tools")
        self.name = name
        self.w = int(width)
        self.h = int(height)
        self.fps = int(fps)
        self.on_log = on_log or (lambda s: None)
        self._sender = None
        self._lock = threading.Lock()
        self._vbuf = None
        self._abuf = None
        self._video_ts = 0
        self._audio_ts = 0
        setattr_ = SendCreateT()
        setattr_.p_ndi_name = name.encode("utf-8")
        setattr_.p_groups = groups.encode("utf-8") if groups else None
        setattr_.clock_video = bool(clock_video)
        setattr_.clock_audio = bool(clock_audio)
        self.d.NDIlib_send_create.argtypes = [ctypes.POINTER(SendCreateT)]
        self.d.NDIlib_send_create.restype = ctypes.c_void_p
        self._sender = self.d.NDIlib_send_create(ctypes.byref(setattr_))
        if not self._sender:
            raise RuntimeError("NDIlib_send_create 失败")
        self.on_log("[NDI] 已创建发送源: " + name)

    def feed_video(self, rgb24_bytes, fourcc=FOURCC_BGRX):
        """发送一帧视频。rgb24_bytes 为 BGRX(4B/像素) 或 RGB24 自动转 BGRX。"""
        if not self._sender:
            return
        w, h = self.w, self.h
        need = w * h * 4
        if len(rgb24_bytes) < w * h * 3:
            return
        if len(rgb24_bytes) == w * h * 3:
            # RGB24 -> BGRX (alpha=255)
            src = rgb24_bytes
            out = bytearray(need)
            j = 0
            for i in range(0, len(src), 3):
                out[j] = src[i + 2]
                out[j + 1] = src[i + 1]
                out[j + 2] = src[i]
                out[j + 3] = 255
                j += 4
            data = bytes(out)
        else:
            data = rgb24_bytes[:need]
        with self._lock:
            self._vbuf = _buf_from_bytes(data)
            vf = VideoFrameV2()
            vf.xres = w
            vf.yres = h
            vf.FourCC = fourcc
            vf.frame_rate_N = float(self.fps)
            vf.frame_rate_D = 1.0
            vf.picture_aspect_ratio = float(w) / float(h)
            vf.frame_format_type = FRAME_PROGRESSIVE
            vf.timecode = ctypes.c_int64(-1).value
            vf.p_data = ctypes.cast(self._vbuf, ctypes.POINTER(ctypes.c_uint8))
            vf.line_stride_in_bytes = w * 4
            vf.p_metadata = None
            vf.timestamp = self._video_ts
            self._video_ts += int(10000000 / max(1, self.fps))  # 100ns 单位
            self.d.NDIlib_send_send_video_v2.argtypes = [ctypes.c_void_p, ctypes.POINTER(VideoFrameV2)]
            self.d.NDIlib_send_send_video_v2(self._sender, ctypes.byref(vf))

    def feed_audio(self, pcm_s16le, sample_rate=48000, channels=2):
        """发送一段音频。pcm_s16le 为交错 16bit 小端，NDI 以 16bit 交错发送。"""
        if not self._sender or not pcm_s16le:
            return
        ch = max(1, int(channels))
        samples = len(pcm_s16le) // (2 * ch)
        if samples <= 0:
            return
        with self._lock:
            self._abuf = _buf_from_bytes(pcm_s16le)
            af = AudioFrameV3()
            af.sample_rate = int(sample_rate)
            af.no_channels = ch
            af.no_samples = samples
            af.timecode = ctypes.c_int64(-1).value
            af.FourCC = FOURCC_AUDIO_16BIT
            af.p_data = ctypes.cast(self._abuf, ctypes.POINTER(ctypes.c_uint8))
            af.channel_stride_in_bytes = 2
            af.p_metadata = None
            af.timestamp = self._audio_ts
            self._audio_ts += int(samples * 10000000.0 / sample_rate)
            self.d.NDIlib_send_send_audio_v3.argtypes = [ctypes.c_void_p, ctypes.POINTER(AudioFrameV3)]
            self.d.NDIlib_send_send_audio_v3(self._sender, ctypes.byref(af))

    def connections(self):
        if not self._sender:
            return 0
        try:
            self.d.NDIlib_send_get_no_connections.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            self.d.NDIlib_send_get_no_connections.restype = ctypes.c_int
            return self.d.NDIlib_send_get_no_connections(self._sender, 0)
        except Exception:
            return 0

    def close(self):
        if self._sender and self.d:
            try:
                self.d.NDIlib_send_destroy.argtypes = [ctypes.c_void_p]
                self.d.NDIlib_send_destroy(self._sender)
            except Exception:
                pass
        self._sender = None
        self.on_log("[NDI] 发送源已关闭")


# ---------------------------------------------------------------- NDI 源发现
class NdiFinder:
    """发现网络中的 NDI 源。"""

    def __init__(self, timeout=3.0):
        self.d = load_dll()
        if not self.d:
            raise RuntimeError("未找到 NDI Runtime DLL")
        self.d.NDIlib_find_create_v2.argtypes = [ctypes.POINTER(FindCreateT)]
        self.d.NDIlib_find_create_v2.restype = ctypes.c_void_p
        fc = FindCreateT()
        fc.show_local_sources = True
        fc.p_groups = None
        fc.p_extra_ips = None
        self._find = self.d.NDIlib_find_create_v2(ctypes.byref(fc))
        if not self._find:
            raise RuntimeError("NDIlib_find_create_v2 失败")
        self._timeout = timeout

    def sources(self, wait=1.0):
        if not self._find:
            return []
        self.d.NDIlib_find_wait_for_sources.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        if wait > 0:
            self.d.NDIlib_find_wait_for_sources(self._find, int(wait * 1000))
        cnt = ctypes.c_uint32(0)
        self.d.NDIlib_find_get_sources.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32]
        self.d.NDIlib_find_get_sources.restype = ctypes.POINTER(SrcT)
        arr = self.d.NDIlib_find_get_sources(self._find, ctypes.byref(cnt), 0)
        out = []
        if arr:
            for i in range(cnt.value):
                try:
                    name = arr[i].p_ndi_name.decode("utf-8", "replace") if arr[i].p_ndi_name else ""
                    out.append(name)
                except Exception:
                    pass
        return sorted(set(out))

    def close(self):
        if self._find and self.d:
            try:
                self.d.NDIlib_find_destroy.argtypes = [ctypes.c_void_p]
                self.d.NDIlib_find_destroy(self._find)
            except Exception:
                pass
        self._find = None


def discover_sources(timeout=2.0):
    """便捷函数：发现 NDI 源名字列表。"""
    f = NdiFinder(timeout)
    try:
        return f.sources(wait=timeout)
    finally:
        f.close()


# ---------------------------------------------------------------- NDI 接收器
class NdiReceiver:
    """连接一个 NDI 源，取视频帧(BGRX)与音频帧(float32 交错)。"""

    RECV_BANDWIDTH_FULL = 0

    def __init__(self, source_name, color_format=FOURCC_BGRX, bandwidth=0, on_log=None):
        self.d = load_dll()
        if not self.d:
            raise RuntimeError("未找到 NDI Runtime DLL")
        self.on_log = on_log or (lambda s: None)
        self.source_name = source_name
        # NDI 连接需要完整源名（含机器名前缀）。若传入的是短名，先通过 finder 解析。
        connect_name = source_name
        if "(" not in source_name:
            try:
                f = NdiFinder()
                time.sleep(0.6)
                allsrc = f.sources(wait=0.5)
                f.close()
                for full in allsrc:
                    if full == source_name or full.endswith("(" + source_name + ")"):
                        connect_name = full
                        break
            except Exception:
                pass
        self.connect_name = connect_name
        rc = RecvCreateV3()
        rc.source_to_connect_to.p_ndi_name = connect_name.encode("utf-8")
        rc.source_to_connect_to.p_url_address = None
        rc.color_format = color_format
        rc.bandwidth = bandwidth
        rc.allow_video_fields = False
        rc.p_ndi_recv_name = None
        self.d.NDIlib_recv_create_v3.argtypes = [ctypes.POINTER(RecvCreateV3)]
        self.d.NDIlib_recv_create_v3.restype = ctypes.c_void_p
        self._recv = self.d.NDIlib_recv_create_v3(ctypes.byref(rc))
        if not self._recv:
            raise RuntimeError("NDIlib_recv_create_v3 失败: " + source_name)
        self._color_format = color_format
        self.on_log("[NDI] 已连接源: " + source_name)

    def capture(self, timeout_ms=100):
        """返回 (kind, obj)。kind: 'video'/'audio'/'none'/'error'。
        video: dict(xres,yres,data BGRX bytes,stride)
        audio: dict(rate,channels,samples,data float32 list/bytes)
        """
        vf = VideoFrameV2Recv()
        af = AudioFrameV2Recv()
        self.d.NDIlib_recv_capture_v3.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(VideoFrameV2Recv),
            ctypes.POINTER(AudioFrameV2Recv), ctypes.c_void_p, ctypes.c_uint32]
        kind = self.d.NDIlib_recv_capture_v3(self._recv, ctypes.byref(vf),
                                             ctypes.byref(af), None, int(timeout_ms))
        if kind == 0:  # NDIlib_frame_type_none
            return ("none", None)
        if kind == 1:  # video
            w, h = vf.xres, vf.yres
            stride = vf.line_stride_in_bytes or (w * 4)
            rows = []
            base = ctypes.cast(vf.p_data, ctypes.POINTER(ctypes.c_uint8))
            for y in range(h):
                row = bytes(ctypes.string_at(ctypes.addressof(base.contents) + y * stride, w * 4))
                rows.append(row)
            data = b"".join(rows)
            info = dict(xres=w, yres=h, fourcc=vf.FourCC, data=data, stride=stride,
                        timestamp=vf.timestamp)
            self.d.NDIlib_recv_free_video_v2.argtypes = [ctypes.c_void_p, ctypes.POINTER(VideoFrameV2Recv)]
            self.d.NDIlib_recv_free_video_v2(self._recv, ctypes.byref(vf))
            return ("video", info)
        if kind == 2:  # audio float32
            n = af.no_samples * af.no_channels
            data = b""
            if af.p_data and n > 0:
                data = ctypes.string_at(af.p_data, n * 4)
            info = dict(rate=af.sample_rate, channels=af.no_channels,
                        samples=af.no_samples, data=data, timestamp=af.timestamp)
            self.d.NDIlib_recv_free_audio_v2.argtypes = [ctypes.c_void_p, ctypes.POINTER(AudioFrameV2Recv)]
            self.d.NDIlib_recv_free_audio_v2(self._recv, ctypes.byref(af))
            return ("audio", info)
        return ("error", None)

    def close(self):
        if self._recv and self.d:
            try:
                self.d.NDIlib_recv_destroy.argtypes = [ctypes.c_void_p]
                self.d.NDIlib_recv_destroy(self._recv)
            except Exception:
                pass
        self._recv = None
        self.on_log("[NDI] 接收器已关闭")


if __name__ == "__main__":
    print("NDI DLL:", find_ndi_dll())
    print("NDI version:", ndi_version())
    try:
        print("Sources:", discover_sources(1.0))
    except Exception as e:
        print("discover error:", e)
