#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
channel_manager.py —— 多路多通道采集转发管理器

把 StreamGateway 封装为可并发运行的"通道"。每个通道独立配置：
  输入源（测试/本机采集/屏幕/摄像头/NDI/URL）× 输出组合（组播/单播/HLS/FLV/RTMP/SRT/NDI/录制）。
管理器负责：添加/删除通道、批量启停、逐通道统计、配置持久化（JSON）。

配合 av_gateway_multi.py 提供多通道 GUI。
"""
import json
import os
import threading
import time

import av_gateway
from av_server import find_ffmpeg, auto_iface_ip


def default_channel(index=1, ffmpeg=""):
    """生成一个默认通道配置。"""
    return {
        "name": "通道 %d" % index,
        "enabled": True,
        "ffmpeg": ffmpeg or (find_ffmpeg() or ""),
        "source": "test",
        "outputs": ["multicast"],
        "group": "239.255.%d.%d" % (43, 100 + index),
        "port": 6000 + index,
        "unicast": "127.0.0.1:%d" % (6001 + index),
        "iface": auto_iface_ip(),
        "ttl": 1,
        "camera": "（无）", "mic": "（无）", "vdevice": "（无）",
        "screen_mode": "desktop", "window_title": "", "screen_region": "0,0,1280,720",
        "screen_audio": "none",
        "brand": "hikvision", "ip": "", "user": "admin", "pwd": "",
        "rtsp_port": 554, "channel": index, "stream": "main", "use_ipc": False,
        "camera_url": "", "ndi_device": "（无）", "ndi_audio": "",
        "url": "", "width": 1280, "height": 720, "fps": 25,
        "vbitrate": 2000, "vcodec": "libx264", "seconds": 0,
        "hls_port": 8088 + index, "flv_port": 8091 + index,
        "rtmp_url": "", "srt_url": "", "ndi_name": "AI-VOX3-CH%d" % index,
        "record_path": "", "realtime": True,
    }


class Channel:
    """单个运行通道，持有一个 StreamGateway 实例。"""

    def __init__(self, cfg, on_log=None):
        self.cfg = dict(cfg)
        self.on_log = on_log or (lambda s: None)
        self.gateway = None
        self.lock = threading.Lock()

    def _log(self, msg):
        self.on_log("[%s] %s" % (self.cfg.get("name", "?"), msg))

    def start(self):
        with self.lock:
            if self.gateway and self.gateway.is_running():
                return True
            gw = av_gateway.StreamGateway(self.cfg, on_log=self._log)
            gw.start()
            self.gateway = gw
        return True

    def stop(self):
        with self.lock:
            if self.gateway:
                self.gateway.stop()
                self.gateway = None

    def is_running(self):
        return bool(self.gateway and self.gateway.is_running())

    def stats(self):
        if self.gateway:
            return self.gateway.stats.snapshot()
        return {"seconds": 0, "mbps": 0.0, "mb": 0.0, "packets": 0}


class ChannelManager:
    """并发管理多个通道。"""

    CONFIG_FILE = os.path.join(os.environ.get("APPDATA", "."), "aivox3_channels.json")

    def __init__(self, on_log=None):
        self.on_log = on_log or (lambda s: None)
        self.channels = []

    def add(self, cfg=None):
        idx = len(self.channels) + 1
        c = dict(cfg) if cfg else default_channel(idx)
        if not c.get("name"):
            c["name"] = "通道 %d" % idx
        ch = Channel(c, on_log=self.on_log)
        self.channels.append(ch)
        return ch

    def remove(self, index):
        if 0 <= index < len(self.channels):
            self.channels[index].stop()
            self.channels.pop(index)

    def start_all(self):
        for ch in self.channels:
            if ch.cfg.get("enabled", True):
                try:
                    ch.start()
                except Exception as e:
                    self.on_log("[%s] 启动失败: %s" % (ch.cfg.get("name"), e))

    def stop_all(self):
        for ch in self.channels:
            ch.stop()

    def stats(self):
        return [ch.stats() for ch in self.channels]

    # ---------------------------------------------------------------- 持久化
    def save(self, path=None):
        path = path or self.CONFIG_FILE
        data = [ch.cfg for ch in self.channels]
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            return True
        except Exception:
            return False

    def load(self, path=None):
        path = path or self.CONFIG_FILE
        if not os.path.isfile(path):
            return False
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.stop_all()
            self.channels = []
            for cfg in data:
                self.channels.append(Channel(cfg, on_log=self.on_log))
            return True
        except Exception:
            return False


if __name__ == "__main__":
    mgr = ChannelManager(on_log=lambda s: print(s))
    mgr.add()
    mgr.add()
    print("通道数:", len(mgr.channels))
    print("通道1 组播:", mgr.channels[0].cfg["group"], mgr.channels[0].cfg["port"])
    print("通道2 组播:", mgr.channels[1].cfg["group"], mgr.channels[1].cfg["port"])
    print("保存配置:", mgr.save())
    print("配置路径:", mgr.CONFIG_FILE)
