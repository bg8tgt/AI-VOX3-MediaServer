#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
profiles.py —— v6 场景组合模板 / 协议预设库 / 配置自动保存与恢复

解决"功能组合分类"和"协议保存设置"：
  · SCENES       按用途分类的一键组合模板（输入×输出×编码参数成套）
  · ProfileLibrary  推流协议预设库（RTMP/SRT/组播/单播/NDI 目标可保存复用）
  · ConfigStore  配置自动防抖落盘、启动自动恢复、导入导出、窗口状态记忆
"""
import json
import os
import shutil
import threading
import time
from collections import OrderedDict

APP_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "AI-VOX3")
CONFIG_FILE = os.path.join(APP_DIR, "mediaserver_v6.json")
PROFILE_FILE = os.path.join(APP_DIR, "protocol_profiles_v6.json")

# ---------------------------------------------------------------- 组合分类
CATEGORIES = ["快速验证", "安防摄像头", "直播转播", "制作导播", "采集录制", "协议桥接", "多来源·矩阵"]

SCENES = [
    dict(id="verify", name="1kHz 测试发流 → 组播+单播", category="快速验证",
         desc="不依赖任何硬件，彩条+1kHz 正弦验证整条链路与接收端",
         patch=dict(source="test", outputs=["multicast", "unicast", "flv"],
                    width=640, height=480, fps=25, vbitrate=800),
         required=[], tips="接收端选「组播」或 VLC 打开 udp://@组播组:端口"),
    dict(id="verify_ndi", name="1kHz 测试发流 → NDI + 组播", category="快速验证",
         desc="验证 NDI 源能否被 OBS/vMix 发现，同时组播分发",
         patch=dict(source="test", outputs=["multicast", "ndi", "flv"],
                    width=640, height=480, fps=25, vbitrate=800),
         required=[], tips="OBS 装 obs-ndi，按源名称搜索；需 NDI Runtime"),
    dict(id="cam_mcast", name="海康/宇视摄像头 → 组播+单播", category="安防摄像头",
         desc="把监控 RTSP 流转成低延迟局域网组播，NVR/大屏/多客户端同时看",
         patch=dict(source="camera", outputs=["multicast", "unicast", "flv", "record"],
                    width=1280, height=720, fps=25, vbitrate=2000),
         required=["ip", "user", "pwd"], tips="选品牌+填 IP 自动生成 RTSP URL；可用「探测摄像头」验证"),
    dict(id="cam_web", name="摄像头 → HLS + HTTP-FLV（网页）", category="安防摄像头",
         desc="手机/微信/网页浏览器可看，兼容性优先",
         patch=dict(source="camera", outputs=["flv", "hls", "record"],
                    width=1280, height=720, fps=25, vbitrate=1500),
         required=["ip", "user", "pwd"], tips="HLS 延迟 3~10s；网页用 ws-flv 更低延迟"),
    dict(id="cam_rtmp", name="摄像头 → RTMP 推流（第三方平台）", category="直播转播",
         desc="推给 SRS / ZLMediaKit / B站 / 抖音直播伴侣，嵌入外部直播链路",
         patch=dict(source="camera", outputs=["rtmp", "multicast", "flv"],
                    width=1280, height=720, fps=25, vbitrate=2500),
         required=["ip", "user", "pwd", "rtmp_url"], tips="RTMP 地址格式 rtmp://host:1935/live/stream"),
    dict(id="screen_ndi", name="电脑屏幕 → NDI（进 OBS/vMix）", category="制作导播",
         desc="桌面/PPT/软件画面作为 NDI 节目源，导播软件直接调用",
         patch=dict(source="screen", screen_mode="desktop", outputs=["ndi", "flv"],
                    width=1280, height=720, fps=25, vbitrate=2000),
         required=[], tips="需要 NDI Runtime；区域采集填 x,y,w,h"),
    dict(id="capture_mcast", name="采集卡/HDMI → 组播 + 录制", category="采集录制",
         desc="导播台、医疗影像、游戏主机 HDMI 输入，低延迟分发并留档",
         patch=dict(source="capture", outputs=["multicast", "flv", "record"],
                    width=1920, height=1080, fps=30, vbitrate=4000),
         required=["vdevice"], tips="用「自动探测」选采集卡设备名；录制默认写临时目录 .ts"),
    dict(id="capture_rtmp", name="采集卡/HDMI → RTMP 直播", category="直播转播",
         desc="HDMI 画面直接推直播平台",
         patch=dict(source="capture", outputs=["rtmp", "flv"],
                    width=1920, height=1080, fps=30, vbitrate=4000),
         required=["vdevice", "rtmp_url"], tips="码率按平台上限调整，通常 3000~6000kbps"),
    dict(id="ndi_bridge", name="NDI 源 → 多协议转发", category="协议桥接",
         desc="把 OBS/vMix 的 NDI 输出桥接成组播/FLV/HLS/RTMP",
         patch=dict(source="ndi", outputs=["multicast", "flv", "hls", "rtmp"],
                    width=1280, height=720, fps=25, vbitrate=2500),
         required=["ndi_device", "rtmp_url"], tips="NDI 输入走 DirectShow NDI Webcam 组件"),
    dict(id="url_bridge", name="网络拉流 → 全协议转发（SRS式）", category="协议桥接",
         desc="从 SRS/ZLM/RTMP/RTSP/HLS/SRT 拉一路流，一次编码扇出全部协议",
         patch=dict(source="url", outputs=["multicast", "unicast", "flv", "hls", "record"],
                    width=1280, height=720, fps=25, vbitrate=2000),
         required=["url"], tips="url 支持 rtmp:// rtsp:// http://…m3u8 udp://@ srt://"),
    dict(id="url_srt", name="网络拉流 → SRT 远程回传", category="协议桥接",
         desc="公网长距离抗抖动回传到远端 SRT 接收端",
         patch=dict(source="url", outputs=["srt", "flv"],
                    width=1280, height=720, fps=25, vbitrate=2000),
         required=["url", "srt_url"], tips="srt://host:port?mode=caller&latency=200，对端先 listener"),
    dict(id="all_out", name="1kHz 测试 → 全协议压力验证", category="快速验证",
         desc="同时打开 8 种输出，检查本机依赖与端口是否齐备",
         patch=dict(source="test", outputs=["multicast", "unicast", "flv", "hls", "ndi", "record"],
                    width=640, height=480, fps=15, vbitrate=600),
         required=[], tips="RTMP/SRT 需另填目标地址才会有输出"),
    # ---------------- v7 新增：多来源 / 矩阵 / 级联 三场景 ----------------
    dict(id="multi_source_backup", name="多来源主备（自动切换）", category="多来源·矩阵",
         desc="一路通道绑定主/备两个来源，主源探测离线时自动 failover 切到备源，业务不中断",
         patch=dict(source="url", outputs=["multicast", "flv", "record"],
                    sources=[], active_source="", failover=True, relay_from="",
                    width=1280, height=720, fps=25, vbitrate=2000),
         required=["url"],
         v7_defaults=dict(sources="['src_主','src_备']（在矩阵里按 primary/backup 绑定；留空则回退用本 cfg 的 url 作临时来源，兼容 v6）",
                          failover="True（主源 offline 时自动切下一个备源）",
                          relay_from="（级联上游，空表示不用）"),
         tips="在「来源中心」注册 2 个来源(如主 RTSP / 备 RTMP)，用「转发矩阵」按 primary/backup 绑到同一通道；"
              "sources 为空则回退用原有 source/url 构建临时来源，行为与 v6 完全一致。"),
    dict(id="fanout", name="一路来源扇出多路通道", category="多来源·矩阵",
         desc="把同一个来源(如一台摄像机)通过矩阵绑定到多个通道，各通道用不同输出格式独立分发",
         patch=dict(source="url", outputs=["multicast", "flv", "hls"],
                    sources=[], active_source="", failover=False, relay_from="",
                    width=1280, height=720, fps=25, vbitrate=2000),
         required=["url"],
         v7_defaults=dict(sources="['src_1']（1 个来源实体被多个通道复用）",
                          failover="False（扇出场景一般不需要主备）",
                          relay_from="（空）"),
         tips="来源是可复用一等实体：注册 1 个来源后，在矩阵里 bind 到 ch1/ch2/ch3 多个通道；"
              "ch1 走组播+FLV、ch2 走 HLS、ch3 走 RTMP，互不干扰；各通道端口按 index 自动错开。"),
    dict(id="relay_chain", name="级联中继（中心→边缘）", category="多来源·矩阵",
         desc="边缘服务器把中心服务器已发布的流(HTTP-TS/组播/FLV)作为 relay 来源再分发，跨机级联不重编码",
         patch=dict(source="relay", outputs=["multicast", "flv"],
                    sources=[], active_source="", failover=False, relay_from="",
                    width=1280, height=720, fps=25, vbitrate=2000),
         required=["relay_from"],
         v7_defaults=dict(sources="[]（relay 由 relay_from 直接指定上游，可不必注册来源）",
                          failover="False",
                          relay_from="上游通道 key（如 live/ch1）或完整 URL（如 http://中心IP:8090/live/ch1.ts、udp://@239.x.x.x:端口）"),
         tips="relay 来源探测本机/上游 HTTP 端口；TS 直通类输出(组播/单播/录制)可 native 复用、零二次编码。"),
]


def scenes_by_category():
    d = OrderedDict((c, []) for c in CATEGORIES)
    for s in SCENES:
        d.setdefault(s["category"], []).append(s)
    return d


# v7.4：内置全模式输出集合 + 自定义场景（与软件端/WEB 共用）
ALL_OUTPUTS = ["multicast", "unicast", "flv", "hls", "rtmp", "srt", "ndi", "record"]
# v10.2：默认输出只保留零额外进程的组播/单播（同一路编码直接 UDP 扇出）。
# FLV / HLS 改为首次拉流时按需启动转封装（ensure_flv / ensure_hls），
# RTMP/SRT 需要填地址、NDI 需要 Runtime、录制需要指定路径才启用。
# 目的：多通道同时运行时不再出现「每通道 5~6 个 ffmpeg」的进程风暴。
DEFAULT_OUTPUTS = ["multicast", "unicast"]
CUSTOM_SCENE_KEY = "custom_scenes"


def get_scene(sid, extra=None):
    """查找场景：先内置，再自定义（extra 为 store 中的自定义场景列表）。"""
    pool = list(SCENES)
    if extra:
        pool = list(extra) + pool  # 自定义优先，便于覆盖同名 id
    for s in pool:
        if s.get("id") == sid:
            return s
    return None


def all_scenes(extra=None):
    """内置 + 自定义场景合并（自定义在前）。"""
    return (list(extra or []) + list(SCENES))


def make_custom_scene(sid, name, desc, patch, category="自定义"):
    """构造一个可直接被 apply_scene / get_scene 消费的自定义场景字典。"""
    return {
        "id": sid, "name": name or sid, "category": category or "自定义",
        "desc": desc or "用户自定义场景", "patch": dict(patch or {}),
        "required": [], "tips": "自定义场景：已在保存时记录当前通道的完整配置，可直接套用。",
    }


def apply_scene(sid, base_cfg, index=1, scene=None, extra=None):
    """把场景模板套到默认通道配置上，并自动错开端口与流ID。

    v7.4：scene 可直接传场景字典（自定义场景），extra 为自定义场景列表。
    """
    s = scene or get_scene(sid, extra)
    cfg = dict(base_cfg or {})
    if not s:
        return cfg
    cfg.update(s.get("patch", {}))
    cfg["scene"] = sid
    cfg["scene_name"] = s["name"]
    cfg["group"] = "239.255.%d.%d" % (43, 100 + index)
    cfg["port"] = 6000 + index
    cfg["unicast"] = "127.0.0.1:%d" % (6100 + index)
    cfg["ndi_name"] = "AI-VOX3-CH%d" % index
    return cfg


def scene_missing_fields(sid, cfg):
    """返回场景必填但当前为空的字段（中文名），用于向导提示。"""
    s = get_scene(sid)
    if not s:
        return []
    names = {"ip": "摄像头 IP", "user": "用户名", "pwd": "密码", "rtmp_url": "RTMP 推流地址",
             "srt_url": "SRT 推流地址", "url": "拉流 URL", "vdevice": "采集卡/摄像头设备",
             "ndi_device": "NDI 源", "relay_from": "级联上游通道/URL"}
    out = []
    for k in s["required"]:
        v = str(cfg.get(k, "") or "").strip()
        if not v or v == "（无）":
            out.append(names.get(k, k))
    return out


# ---------------------------------------------------------------- 协议预设库
DEFAULT_PROFILES = {
    "本机 SRS": dict(rtmp_url="rtmp://127.0.0.1:1935/live/livestream", srt_url="", note="本机 SRS RTMP 推流"),
    "本机 ZLMediaKit": dict(rtmp_url="rtmp://127.0.0.1:1935/live/stream1", srt_url="", note="ZLM RTMP 推流"),
    "局域网组播": dict(group="239.255.43.101", port=6001, ttl=1, note="默认组播组"),
    "SRT 回传": dict(srt_url="srt://127.0.0.1:9000?mode=caller&latency=200", note="本机 SRT listener"),
}


class ProfileLibrary:
    """推流协议目标预设：保存/加载/增删改，随时套用到任意通道。"""
    def __init__(self, path=PROFILE_FILE):
        self.path = path
        self.data = {}
        self.load()

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                self.data = json.load(f)
        except Exception:
            self.data = dict(DEFAULT_PROFILES)
        if not self.data:
            self.data = dict(DEFAULT_PROFILES)
        return self.data

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
            return True
        except Exception:
            return False

    def names(self):
        return list(self.data.keys())

    def get(self, name):
        return dict(self.data.get(name, {}))

    def put(self, name, cfg):
        self.data[name] = dict(cfg)
        return self.save()

    def remove(self, name):
        if name in self.data:
            del self.data[name]
            return self.save()
        return False

    def apply_to(self, name, cfg):
        """把预设中与推流/网络相关的字段套到通道配置。"""
        p = self.get(name)
        keys = ("rtmp_url", "srt_url", "group", "port", "unicast", "ttl", "ndi_name")
        for k in keys:
            if k in p and p[k] not in ("", None):
                cfg[k] = p[k]
        return cfg


# ---------------------------------------------------------------- 配置自动保存
DEFAULT_CONFIG = OrderedDict([
    ("http_port", 8090),
    ("hook_url", ""),
    ("auto_start_server", True),
    ("auto_restore_channels", True),
    ("auto_start_channels", False),
    ("auto_save", True),
    ("watchdog", True),
    ("channels", []),
    ("sources", []),          # v7 新增可选顶层键：来源池持久化（旧配置无此键时回退为空列表）
    ("matrix", []),           # v7 新增可选顶层键：转发矩阵绑定边持久化
    ("window", "1420x920"),
    ("last_scene", "verify"),
    ("custom_scenes", []),    # v7.4 自定义场景（用户可在场景向导保存当前通道配置）
])


class ConfigStore:
    """配置持久化：防抖自动落盘、启动自动恢复、导入导出。"""
    def __init__(self, path=CONFIG_FILE):
        self.path = path
        self.data = dict(DEFAULT_CONFIG)
        self._timer = None
        self._lock = threading.Lock()
        self.load()

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            merged = dict(DEFAULT_CONFIG)
            merged.update(d or {})
            self.data = merged
        except Exception:
            self.data = dict(DEFAULT_CONFIG)
        # v7：sources / matrix 为新增可选顶层键。旧配置缺这两个键时回退为空列表（不抛异常、
        # 不覆盖旧数据）；并强制为独立列表副本，避免多实例共享 DEFAULT_CONFIG 里的同一 list 对象。
        for k in ("sources", "matrix"):
            v = self.data.get(k)
            self.data[k] = list(v) if isinstance(v, (list, tuple)) else []
        return self.data

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value, autosave=True):
        self.data[key] = value
        if autosave and self.data.get("auto_save", True):
            self.schedule_save()

    def update(self, d, autosave=True):
        self.data.update(d)
        if autosave and self.data.get("auto_save", True):
            self.schedule_save()

    def schedule_save(self, delay=1.2):
        with self._lock:
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(delay, self.flush)
            self._timer.daemon = True
            self._timer.start()

    def flush(self):
        with self._lock:
            if self._timer:
                self._timer.cancel()
                self._timer = None
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.data, f, ensure_ascii=False, indent=2)
                os.replace(tmp, self.path)
                return True
            except Exception:
                return False

    def export(self, dst):
        self.flush()
        try:
            shutil.copy(self.path, dst)
            return True
        except Exception:
            return False

    def import_from(self, src):
        try:
            with open(src, "r", encoding="utf-8") as f:
                d = json.load(f)
            self.data.update(d)
            self.flush()
            return True
        except Exception:
            return False


if __name__ == "__main__":
    print("场景分类：")
    for cat, items in scenes_by_category().items():
        print(" ", cat, "→", ", ".join(x["name"] for x in items))
    lib = ProfileLibrary()
    print("协议预设：", lib.names())
    cs = ConfigStore()
    print("配置文件：", cs.path, "存在:", os.path.exists(cs.path))
