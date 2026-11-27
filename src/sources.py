#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sources.py —— v7 来源池（Source 一等实体）

把「来源」从通道里解耦成可注册 / 可探测 / 可复用的一等实体：
  · 一个来源可绑定到多个通道（一路来源扇出多路）
  · 一个通道可绑定多个来源（主备）
  · 健康探测真实执行且有超时：url/relay 用 ffprobe/ffmpeg 短连（后台线程 + subprocess
    timeout，绝不阻塞主流程）；capture/screen/ndi 用 dshow 设备名与已探测能力比对；
    test 恒 online；relay 先探测本机端口。探测失败写 last_error，绝不写死「全部 online」。

字段严格按 V7_CONTRACT.md 第 2 节。refs 由矩阵推导，不持久化。
"""
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
from collections import OrderedDict

try:
    from av_server import find_ffmpeg
except Exception:
    find_ffmpeg = None

try:
    import camera_presets
except Exception:
    camera_presets = None

try:
    CREATE_NO_WINDOW = 0x08000000
except Exception:
    CREATE_NO_WINDOW = 0

PROBE_TIMEOUT = 4           # 单次外部探测 subprocess 超时（秒）
PROBE_JOIN_TIMEOUT = 5      # 后台线程 join 兜底（秒）
HEALTH = ("unknown", "online", "offline")
SOURCE_TYPES = ("test", "capture", "screen", "camera", "ndi", "url", "relay", "soundcard")

# 可持久化字段（refs 由矩阵推导，不落盘）
_PERSIST_KEYS = ("id", "name", "type", "format", "url", "device", "cfg",
                 "health", "last_probe", "last_error", "enabled", "tags")


def _default_source(sid):
    return {
        "id": sid,
        "name": sid,
        "type": "test",
        "format": "",
        "url": "",
        "device": "",
        "cfg": {},
        "health": "unknown",
        "last_probe": 0.0,
        "last_error": "",
        "enabled": True,
        "tags": [],
        "refs": [],
    }


class SourcePool:
    """来源池：一等实体 CRUD + 真实健康探测。线程安全（RLock）。"""

    def __init__(self, ffmpeg="", on_log=None):
        self._sources = OrderedDict()
        self._seq = 0
        self._lock = threading.RLock()
        self.matrix = None                 # 由 MediaServer 注入，用于推导 refs
        if not ffmpeg:
            try:
                ffmpeg = find_ffmpeg() if find_ffmpeg else ""
            except Exception:
                ffmpeg = ""
        self.ffmpeg = ffmpeg or (shutil.which("ffmpeg") or "")
        self.on_log = on_log or (lambda s: None)

    def log(self, s):
        try:
            self.on_log("[来源] " + s)
        except Exception:
            pass

    # ---------------------------------------------------------------- CRUD
    def add(self, cfg):
        """注册一个来源，自动分配 id（src_1、src_2…）。返回 (id, err)。"""
        cfg = dict(cfg or {})
        t = str(cfg.get("type", "test") or "test").strip().lower()
        if t not in SOURCE_TYPES:
            return "", "未知来源类型: %s" % t
        # v7.7：网络摄像头 / 网络拉流必须填地址（否则通道无法起流）
        if t in ("camera", "url") and not str(cfg.get("url", "") or "").strip():
            return "", "网络摄像头 / 网络拉流必须填入地址（URL），例如 rtsp://… / rtmp://… / http://…"
        scfg = cfg.get("cfg", {})
        if isinstance(scfg, str):
            try:
                scfg = json.loads(scfg) if scfg.strip() else {}
            except Exception as e:
                return "", "cfg 非法 JSON: %s" % e
        if not isinstance(scfg, dict):
            return "", "cfg 必须是对象"
        tags = cfg.get("tags", [])
        if isinstance(tags, str):
            tags = [x.strip() for x in tags.split(",") if x.strip()]
        with self._lock:
            self._seq += 1
            sid = "src_%d" % self._seq
            s = _default_source(sid)
            s["name"] = str(cfg.get("name", sid) or sid)
            s["type"] = t
            s["format"] = str(cfg.get("format", "") or "")
            s["url"] = str(cfg.get("url", "") or "")
            s["device"] = str(cfg.get("device", "") or "")
            s["cfg"] = dict(scfg)
            s["enabled"] = bool(cfg.get("enabled", True))
            s["tags"] = list(tags or [])
            self._sources[sid] = s
        return sid, ""

    def remove(self, id):
        with self._lock:
            return self._sources.pop(id, None) is not None

    def _refs_of(self, sid):
        m = getattr(self, "matrix", None)
        if m is not None and hasattr(m, "channels_for_source"):
            try:
                return list(m.channels_for_source(sid))
            except Exception:
                return []
        return []

    def _public(self, s):
        """对外视图：补齐由矩阵推导的 refs，返回副本（不暴露内部对象）。"""
        d = dict(s)
        d["cfg"] = dict(s.get("cfg") or {})
        d["tags"] = list(s.get("tags") or [])
        d["refs"] = self._refs_of(s["id"])
        return d

    def get(self, id):
        with self._lock:
            s = self._sources.get(id)
            return self._public(s) if s else None

    def values(self):
        return self.to_list()

    def to_list(self):
        with self._lock:
            return [self._public(s) for s in self._sources.values()]

    def update(self, id, patch):
        """更新任意可写字段；id/refs 不可改。返回更新后的 Source 或 None。"""
        patch = dict(patch or {})
        if isinstance(patch.get("cfg"), str):
            try:
                patch["cfg"] = json.loads(patch["cfg"]) if patch["cfg"].strip() else {}
            except Exception:
                patch["cfg"] = {}
        if isinstance(patch.get("enabled"), str):
            patch["enabled"] = patch["enabled"].lower() in ("1", "true", "yes", "on")
        if isinstance(patch.get("tags"), str):
            patch["tags"] = [x.strip() for x in patch["tags"].split(",") if x.strip()]
        allowed = ("name", "type", "format", "url", "device", "cfg",
                   "health", "last_error", "enabled", "tags")
        with self._lock:
            s = self._sources.get(id)
            if not s:
                return None
            # v7.7：编辑后合并结果若是网络摄像头/网络拉流，仍必须有地址（先校验再改，失败不动原数据）
            _nt = str(patch.get("type", s.get("type")) or s.get("type") or "test").strip().lower()
            _nu = str(patch.get("url", s.get("url")) or s.get("url") or "").strip()
            if _nt in ("camera", "url") and not _nu:
                raise ValueError("网络摄像头 / 网络拉流必须填入地址（URL），请填写地址后再保存")
            for k in allowed:
                if k not in patch:
                    continue
                v = patch[k]
                if k == "type" and str(v).lower() not in SOURCE_TYPES:
                    continue
                if k == "health" and v not in HEALTH:
                    continue
                if k == "cfg" and not isinstance(v, dict):
                    continue
                if k == "tags" and not isinstance(v, list):
                    continue
                s[k] = v
            return self._public(s)

    # ---------------------------------------------------------------- 持久化
    def dump(self):
        """落盘列表：不含 refs（由矩阵推导），其余字段全保留，保证 dump/load 往返一致。"""
        with self._lock:
            out = []
            for s in self._sources.values():
                d = {}
                for k in _PERSIST_KEYS:
                    v = s.get(k)
                    d[k] = dict(v or {}) if k == "cfg" else (
                        list(v or []) if k == "tags" else v)
                out.append(d)
            return out

    def load(self, items):
        """从 dump() 的结果恢复；旧配置缺 sources 键时传 [] 即可。"""
        items = list(items or [])
        with self._lock:
            self._sources = OrderedDict()
            self._seq = 0
            for raw in items:
                if not isinstance(raw, dict):
                    continue
                sid = str(raw.get("id") or "").strip()
                if not sid:
                    self._seq += 1
                    sid = "src_%d" % self._seq
                s = _default_source(sid)
                for k in _PERSIST_KEYS:
                    if k == "id" or k not in raw:
                        continue
                    v = raw[k]
                    if k == "cfg" and not isinstance(v, dict):
                        v = {}
                    if k == "tags" and not isinstance(v, list):
                        v = []
                    s[k] = v
                try:
                    if sid.startswith("src_"):
                        n = int(sid[4:])
                        if n > self._seq:
                            self._seq = n
                except Exception:
                    pass
                self._sources[sid] = s
        return len(self._sources)

    # ---------------------------------------------------------------- 健康探测
    def probe(self, id):
        """探测单个来源，返回 {id, health, error, last_probe}。真实执行，后台线程 + 超时兜底。"""
        with self._lock:
            s = self._sources.get(id)
            snap = dict(s) if s else None
        if not snap:
            return {"id": id, "health": "unknown", "error": "source not found",
                    "last_probe": 0.0}
        box = {}
        done = threading.Event()

        def worker():
            try:
                h, err = self._probe_sync(snap)
            except Exception as e:
                h, err = "offline", "probe exception: %s" % e
            box["h"], box["err"] = h, err
            done.set()

        threading.Thread(target=worker, daemon=True).start()
        if not done.wait(PROBE_JOIN_TIMEOUT):
            h, err = "offline", "probe timeout (>%ss)" % PROBE_JOIN_TIMEOUT
        else:
            h, err = box.get("h", "unknown"), box.get("err", "")
        return self._apply_health(id, h, err)

    def probe_all(self):
        """并行探测全部来源，返回 [{id, health}]。总耗时约等于单次探测，不随来源数线性增长。"""
        with self._lock:
            snaps = [(sid, dict(s)) for sid, s in self._sources.items()]
        results = {}
        rlock = threading.Lock()
        threads = []

        def worker(sid, snap):
            try:
                h, err = self._probe_sync(snap)
            except Exception as e:
                h, err = "offline", "probe exception: %s" % e
            with rlock:
                results[sid] = (h, err)

        for sid, snap in snaps:
            t = threading.Thread(target=worker, args=(sid, snap), daemon=True)
            t.start()
            threads.append(t)
        deadline = time.time() + PROBE_JOIN_TIMEOUT
        for t in threads:
            t.join(max(0.0, deadline - time.time()))
        out = []
        for sid, _ in snaps:
            if sid in results:
                h, err = results[sid]
            else:
                h, err = "offline", "probe timeout (>%ss)" % PROBE_JOIN_TIMEOUT
            r = self._apply_health(sid, h, err)
            out.append({"id": sid, "health": r["health"]})
        return out

    def _apply_health(self, id, h, err):
        with self._lock:
            s = self._sources.get(id)
            if not s:
                return {"id": id, "health": h, "error": err, "last_probe": time.time()}
            s["health"] = h
            s["last_error"] = err or ""
            s["last_probe"] = time.time()
            return {"id": id, "health": h, "error": err or "",
                    "last_probe": s["last_probe"]}

    def _probe_sync(self, s):
        """真正的探测逻辑（同步），返回 (health, error)。由后台线程调用。"""
        t = (s.get("type") or "test").lower()
        if t == "test":
            return "online", ""                       # 契约：test 恒 online
        if t in ("url", "relay"):
            url = (s.get("url") or "").strip() or str((s.get("cfg") or {}).get("url", "") or "").strip()
            if not url:
                return "unknown", "未填写 URL"
            if t == "relay":
                ok, err = self._probe_http_port(url)   # 契约：relay 先探测本机端口
                if not ok:
                    return "offline", err
            return self._probe_media(url)
        if t == "camera":
            url = self._camera_url(s)
            if not url:
                return "unknown", "摄像头 URL 无法生成（缺少 ip 或 url）"
            return self._probe_media(url)
        if t == "soundcard":
            # 声卡来源：设备名在 cfg.soundcard，用同一套 dshow 枚举比对（含 USB 声卡）
            cfg = dict(s.get("cfg") or {})
            s2 = dict(s)
            s2["device"] = str(cfg.get("soundcard") or "").strip()
            if not s2["device"]:
                return "unknown", "未选择声卡设备"
            return self._probe_device(s2, "soundcard")
        if t in ("capture", "screen", "ndi"):
            return self._probe_device(s, t)
        return "unknown", "未知来源类型: %s" % t

    def _probe_media(self, url):
        """ffprobe/ffmpeg 短连：真实外部证据，subprocess timeout=4s。"""
        ff = self.ffmpeg
        probe = ""
        if ff:
            cand = os.path.join(os.path.dirname(ff), "ffprobe.exe")
            if os.path.isfile(cand):
                probe = cand
        if not probe:
            probe = shutil.which("ffprobe") or ""
        timeout_us = str(PROBE_TIMEOUT * 1000000)
        if probe:
            cmd = [probe, "-v", "error", "-rw_timeout", timeout_us,
                   "-analyzeduration", "1000000", "-probesize", "1000000"]
            if url.startswith(("rtsp://", "rtsps://")):
                cmd += ["-rtsp_transport", "tcp"]
            cmd += ["-show_entries", "format=format_name", "-of", "default=nw=1", url]
        elif ff:
            cmd = [ff, "-hide_banner", "-loglevel", "error", "-rw_timeout", timeout_us,
                   "-analyzeduration", "1000000", "-probesize", "1000000"]
            if url.startswith(("rtsp://", "rtsps://")):
                cmd += ["-rtsp_transport", "tcp"]
            cmd += ["-i", url, "-t", "0.1", "-f", "null", "-"]
        else:
            return "unknown", "本机未找到 ffmpeg/ffprobe，无法探测 URL"
        try:
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=PROBE_TIMEOUT, creationflags=CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired:
            return "offline", "探测超时(%ss): %s" % (PROBE_TIMEOUT, url)
        except FileNotFoundError:
            return "unknown", "探测程序不存在"
        except Exception as e:
            return "offline", "探测异常: %s" % e
        if r.returncode == 0:
            out = (r.stdout or b"").decode("utf-8", "replace").strip()
            if probe and not out:
                return "offline", "连上但未探测到媒体流（空响应）"
            return "online", ""
        lines = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        msg = lines[-1] if lines else "returncode=%s" % r.returncode
        return "offline", ("连接失败: %s" % msg)[:300]

    def _probe_http_port(self, url):
        """relay：解析 URL 端口做一次 TCP 连通性探测（非 HTTP 类交给媒体探测）。"""
        try:
            u = urllib.parse.urlparse(url)
            if u.scheme not in ("http", "https", "rtmp", "rtsp", "srt"):
                return True, ""
            host = u.hostname or "127.0.0.1"
            port = u.port or {"http": 80, "https": 443, "rtmp": 1935,
                              "rtsp": 554, "srt": 9000}.get(u.scheme, 80)
            with socket.create_connection((host, port), timeout=2):
                return True, ""
        except Exception as e:
            return False, "本机端口不可达: %s" % e

    def _camera_url(self, s):
        cfg = dict(s.get("cfg") or {})
        if (s.get("url") or "").strip():
            return s["url"].strip()
        if (cfg.get("camera_url") or "").strip():
            return str(cfg["camera_url"]).strip()
        if camera_presets and str(cfg.get("ip") or "").strip():
            try:
                return camera_presets.build_url(
                    brand=cfg.get("brand", "hikvision"), ip=cfg.get("ip", ""),
                    user=cfg.get("user", ""), pwd=cfg.get("pwd", ""),
                    port=cfg.get("rtsp_port"), channel=int(cfg.get("channel", 1) or 1),
                    stream=cfg.get("stream_type", "main"),
                    use_ipc=bool(cfg.get("use_ipc", False)))
            except Exception:
                return ""
        return ""

    def _dshow_names(self):
        """短连枚举 dshow 设备名（timeout=3s）。返回 None=枚举失败，list=设备名（可空）。"""
        if not self.ffmpeg:
            return None
        try:
            r = subprocess.run([self.ffmpeg, "-hide_banner", "-list_devices", "true",
                                "-f", "dshow", "-i", "dummy"],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=3, creationflags=CREATE_NO_WINDOW)
        except Exception:
            return None
        text = r.stdout.decode("utf-8", "replace")
        return re.findall(r'"([^"]+)"\s*\((?:video|audio)\)', text)

    def _probe_device(self, s, t):
        """capture/screen/ndi：用 dshow 设备名与已探测能力比对；无法确认一律 unknown，绝不写死 online。"""
        cfg = dict(s.get("cfg") or {})
        dev = (s.get("device") or "").strip() or str(
            cfg.get("vdevice") or cfg.get("ndi_device") or "").strip()
        if not dev or dev == "（无）":
            tip = "（屏幕采集需桌面会话，未实时探测）" if t == "screen" else ""
            return "unknown", "未选择设备名" + tip
        names = self._dshow_names()
        if names is None:
            return "unknown", "无法枚举 dshow 设备（枚举失败/超时）"
        if not names:
            return "unknown", "未枚举到任何 dshow 设备，无法确认 '%s'" % dev
        if dev in names:
            return "online", ""
        return "offline", "设备名未在探测列表中: %s（可用: %s）" % (dev, ", ".join(names[:5]))
