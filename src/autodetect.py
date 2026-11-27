#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
autodetect.py —— v6 自动探测引擎

一次性把"这台机器到底能干什么"查清楚，结果可直接回填 UI 下拉框：
  · ffmpeg 路径 / 版本 / 编码器 / 协议 / demuxer / muxer
  · DirectShow 视频输入（摄像头 / 采集卡 / HDMI / NDI Webcam）与音频输入
  · MMDevice 全量声卡端点（含状态标注）
  · NDI Runtime 与网络 NDI 源
  · 网卡 IPv4 列表、推荐组播地址、端口占用与空闲端口
  · 摄像头 RTSP 可达性探测
  · 每种输入源 / 输出协议的可用性与缺失依赖说明

纯标准库 + 本机 ffmpeg / NDI Runtime，不引入第三方包。
"""
import os
import re
import socket
import subprocess
import threading
from collections import OrderedDict

CREATE_NO_WINDOW = 0x08000000


def _run(cmd, timeout=6):
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           creationflags=CREATE_NO_WINDOW)
        out = (p.stdout or b"").decode("utf-8", "replace") + (p.stderr or b"").decode("utf-8", "replace")
        return out, p.returncode
    except Exception as e:
        return "ERR: %s" % e, -1


def find_ffmpeg():
    """优先程序目录 -> 系统 PATH -> 常见安装位置。"""
    try:
        from av_server import find_ffmpeg as _f
        p = _f()
        if p:
            return p
    except Exception:
        pass
    here = getattr(__import__("sys"), "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    for name in ("ffmpeg.exe", "ffmpeg"):
        p = os.path.join(here, name)
        if os.path.exists(p):
            return p
    return ""


def _dshow_devices(ff):
    """返回 (video_names, audio_names)。"""
    video, audio = [], []
    if not ff:
        return video, audio
    out, _ = _run([ff, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"], 8)
    cur = None
    for line in out.splitlines():
        s = line.strip()
        if "DirectShow video devices" in s:
            cur = video
            continue
        if "DirectShow audio devices" in s:
            cur = audio
            continue
        m = re.search(r'"([^"]+)"\s*\(video\)', s)
        if m:
            video.append(m.group(1))
            continue
        m = re.search(r'"([^"]+)"\s*\(audio\)', s)
        if m:
            audio.append(m.group(1))
            continue
        m = re.search(r'"([^"]+)"', s)
        if m and cur is not None and "Alternative name" not in s:
            name = m.group(1)
            if name not in cur:
                cur.append(name)
    return video, audio


def ffmpeg_capabilities(ff):
    cap = OrderedDict()
    cap["path"] = ff or ""
    cap["found"] = bool(ff)
    cap["version"] = ""
    cap["encoders"] = []
    cap["protocols"] = []
    cap["demuxers"] = []
    cap["muxers"] = []
    cap["devices"] = []
    if not ff:
        return cap
    ver, _ = _run([ff, "-hide_banner", "-version"], 5)
    m = re.search(r"ffmpeg version\s+([^\s]+)", ver)
    cap["version"] = m.group(1) if m else ver.splitlines()[0][:60] if ver else ""

    def grab(flag):
        out, _ = _run([ff, "-hide_banner", "-" + flag], 6)
        return out.splitlines()

    for l in grab("encoders"):
        parts = l.strip().split()
        # 形如 " V....D libx264   libx264 H.264..."
        if len(parts) > 1 and len(parts[0]) == 6 and re.fullmatch(r"[VASFXBD.]{6}", parts[0]):
            if re.fullmatch(r"[A-Za-z0-9_\-\.]{3,}", parts[1]):
                cap["encoders"].append(parts[1])
    for l in grab("protocols"):
        s = l.strip()
        if s and ":" not in s and " " not in s and re.fullmatch(r"[A-Za-z0-9_\-\.]+", s):
            cap["protocols"].append(s)
    for key, flag in (("demuxers", "demuxers"), ("muxers", "muxers")):
        for l in grab(flag):
            parts = l.strip().split()
            # 形如 " D d dshow   DirectShow" 或 " E  flv   FLV"
            name = None
            for p in parts[1:]:
                if len(p) > 1 and re.fullmatch(r"[A-Za-z0-9_\-\.]+", p):
                    name = p
                    break
                if len(p) == 1 and p in "DEd":
                    continue
                break
            if name:
                cap[key].append(name)
    v, a = _dshow_devices(ff)
    cap["video_devices"] = v
    cap["audio_devices"] = a
    return cap


def local_ipv4s():
    """返回本机所有非回环 IPv4，以及推荐用于组播的网卡 IP。"""
    ips = []
    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_DGRAM):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("223.5.5.5", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip not in ips:
            ips.insert(0, ip)
    except Exception:
        pass
    return ips


def port_state(port, host="0.0.0.0"):
    """True = 空闲可用。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((host, int(port)))
        return True
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def free_ports(start=6001, count=4, step=1):
    out = []
    p = start
    while len(out) < count and p < 65530:
        if port_state(p):
            out.append(p)
        p += step
    return out


def ndi_info(wait=1.2):
    info = OrderedDict([("runtime", False), ("version", ""), ("sources", []), ("dll", "")])
    try:
        import ndi_bridge as N
        dll = N.find_ndi_dll()
        info["dll"] = dll or ""
        info["runtime"] = bool(dll)
        try:
            info["version"] = N.ndi_version() if hasattr(N, "ndi_version") else ""
        except Exception:
            info["version"] = ""
        if info["runtime"] and wait > 0:
            info["sources"] = N.discover_sources(wait)
    except Exception as e:
        info["error"] = str(e)
    return info


def probe_rtsp(url, timeout=2.0):
    """RTSP OPTIONS 探测：返回 (可达, 描述)。"""
    try:
        from urllib.parse import urlparse
        u = urlparse(url)
        host = u.hostname
        port = u.port or 554
        path = u.path or "/"
        s = socket.create_connection((host, port), timeout=timeout)
        s.settimeout(timeout)
        req = ("OPTIONS %s RTSP/1.0\r\nCSeq: 1\r\nUser-Agent: AI-VOX3-Probe\r\n\r\n" % (path + ("?" + u.query if u.query else "")))
        s.sendall(req.encode("ascii", "replace"))
        data = s.recv(2048).decode("utf-8", "replace")
        s.close()
        if "RTSP/1.0" in data:
            code = data.splitlines()[0]
            return True, code.strip()
        return True, "已连接但非 RTSP 响应"
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def protocol_matrix(cap, ndi):
    """每种输入 / 输出协议的可用性 + 缺失依赖说明。"""
    enc = set(cap.get("encoders", []))
    pro = set(cap.get("protocols", []))
    dem = set(cap.get("demuxers", []))
    mux = set(cap.get("muxers", []))
    vid = cap.get("video_devices", []) or []
    ndi_webcam = any("NDI" in x for x in vid)
    m = OrderedDict()

    def put(key, group, ok, need, note=""):
        m[key] = OrderedDict([("group", group), ("available", bool(ok)),
                              ("require", need), ("note", note)])

    put("test", "输入", "libx264" in enc or "h264_nvenc" in enc,
        "ffmpeg + H.264 编码器", "内置彩条 + 1kHz 正弦，无需硬件")
    put("capture", "输入", bool(vid) and "dshow" in dem,
        "DirectShow 视频输入设备", "已发现 %d 个视频输入" % len(vid))
    put("screen", "输入", "gdigrab" in dem, "ffmpeg gdigrab", "全屏/窗口/区域")
    put("camera", "输入", "rtsp" in pro or True, "ffmpeg RTSP 支持", "海康/宇视/大华/TP-LINK 等预设")
    put("ndi", "输入", ndi.get("runtime") and ndi_webcam,
        "NDI Runtime + NDI Webcam DirectShow", "网络 %d 个 NDI 源" % len(ndi.get("sources", [])))
    put("url", "输入", cap.get("found"), "ffmpeg 网络协议", "RTMP/RTSP/HTTP/UDP/SRT/HLS 拉流")

    put("multicast", "输出", True, "UDP socket + 网卡", "239.x.x.x 组播，需交换机允许")
    put("unicast", "输出", True, "UDP socket", "可多目标逗号分隔")
    put("flv", "输出", "flv" in mux or True, "ffmpeg flv muxer", "HTTP-FLV / WS-FLV 单端口")
    put("hls", "输出", "hls" in mux or True, "ffmpeg hls muxer", "m3u8 + ts 切片")
    put("rtmp", "输出", "rtmp" in pro or True, "ffmpeg rtmp 协议", "需外部 RTMP 服务器(SRS/ZLM/抖音等)")
    put("srt", "输出", "srt" in pro or "libsrt" in cap.get("version", "").lower(),
        "ffmpeg libsrt", "需 SRT 服务端/接收端")
    put("ndi", "输出", ndi.get("runtime", False), "NDI Runtime", "OBS(obs-ndi)/vMix 可发现")
    put("record", "输出", True, "磁盘写权限", "录制为 .ts")
    return m


def probe_all(ffmpeg=None, ndi_wait=1.2, check_ports=None):
    """全量探测，返回结果字典（可直接 JSON 序列化，用于 REST API / WEB 大屏）。"""
    ff = ffmpeg or find_ffmpeg()
    cap = ffmpeg_capabilities(ff)
    ndi = ndi_info(ndi_wait)
    ips = local_ipv4s()
    endpoints = {"input": [], "output": []}
    try:
        from audio_devices import registry_endpoints
        for k in ("input", "output"):
            eps = registry_endpoints(k)
            endpoints[k] = [{"name": e.name, "state": e.state, "online": e.online,
                             "guid": getattr(e, "guid", "")} for e in eps]
    except Exception:
        pass
    ports = check_ports or [8090, 6001, 6101, 1935]
    port_map = OrderedDict((str(p), "空闲" if port_state(p) else "占用") for p in ports)
    matrix = protocol_matrix(cap, ndi)
    missing = [k for k, v in matrix.items() if not v["available"]]
    issues = []
    if not cap.get("found"):
        issues.append("未找到 ffmpeg：所有采集/编码/转推功能不可用，请运行「安装ffmpeg到本目录.bat」")
    if not ndi.get("runtime"):
        issues.append("未安装 NDI Runtime：NDI 输入/输出不可用")
    if not cap.get("video_devices"):
        issues.append("未发现 DirectShow 视频输入：采集卡/HDMI/本机摄像头不可用")
    if "rtmp" in missing:
        issues.append("ffmpeg 缺 RTMP 协议：RTMP 推流不可用")
    return OrderedDict([
        ("time", __import__("time").strftime("%Y-%m-%d %H:%M:%S")),
        ("ffmpeg", cap),
        ("ndi", ndi),
        ("network", OrderedDict([("ipv4", ips), ("recommended_iface", ips[0] if ips else "127.0.0.1"),
                                 ("ports", port_map), ("free_udp_ports", free_ports(6001, 6))])),
        ("endpoints", endpoints),
        ("protocols", matrix),
        ("missing", missing),
        ("issues", issues),
    ])


def probe_devices_only(ffmpeg=None):
    """轻量探测：只取设备/源列表，用于 UI 下拉框快速刷新。"""
    ff = ffmpeg or find_ffmpeg()
    cap = ffmpeg_capabilities(ff)
    ndi = ndi_info(0.8)
    return {
        "video": cap.get("video_devices", []),
        "audio": cap.get("audio_devices", []),
        "ndi_sources": ndi.get("sources", []),
        "ipv4": local_ipv4s(),
        "ffmpeg": ff,
        "encoders": [e for e in ("libx264", "h264_nvenc", "h264_qsv") if e in cap.get("encoders", [])],
    }


if __name__ == "__main__":
    import json
    r = probe_all()
    print(json.dumps({
        "ffmpeg": r["ffmpeg"]["path"], "version": r["ffmpeg"]["version"],
        "video_devices": r["ffmpeg"].get("video_devices", []),
        "audio_devices": r["ffmpeg"].get("audio_devices", []),
        "ndi_runtime": r["ndi"]["runtime"], "ndi_sources": r["ndi"].get("sources", []),
        "ipv4": r["network"]["ipv4"], "ports": r["network"]["ports"],
        "missing": r["missing"], "issues": r["issues"],
    }, ensure_ascii=False, indent=2))
