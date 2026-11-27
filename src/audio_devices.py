#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
audio_devices.py —— Windows 音频设备统一枚举（纯标准库）
=====================================================================================
解决 waveIn/waveOut(MME) 只列"当前在线的少数设备、且名称被裁到 32 字符"的问题。

数据来源：
  1) MMDevices 注册表（全部端点，含 USB 声卡 / 立体声混音 / 未插入的历史设备）
     HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\MMDevices\\Audio\\Capture|Render
     每个端点有 DeviceState 与 Properties：
       PKEY_Device_FriendlyName = {a45c254e-df1c-4efd-8020-67d146a850e0},2
       PKEY_Device_InterfaceDesc= {b3f8fa53-0004-438e-9003-51a46e139bfc},6
  2) waveIn/waveOut 的序号（真正能拿来 open 的 MME 设备）
     用"名称前缀匹配"把注册表端点映射到 MME 序号；映射不上的标"未映射/离线"。

对外接口：
  list_devices(kind="input"|"output") -> [AudioDevice, ...]
    每个 AudioDevice: .index(MME序号或None) .name(完整) .state(中文) .online(bool) .label(下拉框文本)
  wave_index_for(endpoint_guid, kind) -> int|None
"""
import ctypes
import os
import re
import sys
import winreg

# ---------------------------------------------------------------- MME 设备（真实可 open）
WAVE_FORMAT_PCM = 1
CALLBACK_NULL = 0
MMSYSERR_NOERROR = 0


class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [("wFormatTag", ctypes.c_ushort), ("nChannels", ctypes.c_ushort),
                ("nSamplesPerSec", ctypes.c_uint), ("nAvgBytesPerSec", ctypes.c_uint),
                ("nBlockAlign", ctypes.c_ushort), ("wBitsPerSample", ctypes.c_ushort),
                ("cbSize", ctypes.c_ushort)]


class WAVEINCAPSW(ctypes.Structure):
    _fields_ = [("wMid", ctypes.c_ushort), ("wPid", ctypes.c_ushort),
                ("vDriverVersion", ctypes.c_uint), ("szPname", ctypes.c_wchar * 32),
                ("dwFormats", ctypes.c_uint), ("wChannels", ctypes.c_ushort),
                ("wReserved1", ctypes.c_ushort), ("dwSupport", ctypes.c_uint)]


class WAVEOUTCAPSW(ctypes.Structure):
    _fields_ = [("wMid", ctypes.c_ushort), ("wPid", ctypes.c_ushort),
                ("vDriverVersion", ctypes.c_uint), ("szPname", ctypes.c_wchar * 32),
                ("dwFormats", ctypes.c_uint), ("wChannels", ctypes.c_ushort),
                ("wReserved1", ctypes.c_ushort), ("dwSupport", ctypes.c_uint)]


_winmm = ctypes.windll.winmm
_winmm.waveInGetNumDevs.restype = ctypes.c_uint
_winmm.waveInGetDevCapsW.argtypes = [ctypes.c_uint, ctypes.POINTER(WAVEINCAPSW), ctypes.c_uint]
_winmm.waveOutGetNumDevs.restype = ctypes.c_uint
_winmm.waveOutGetDevCapsW.argtypes = [ctypes.c_uint, ctypes.POINTER(WAVEOUTCAPSW), ctypes.c_uint]


def mme_devices(kind="input"):
    """返回 [(序号, 名称)]，MME/waveIn 实际可打开的设备。"""
    out = []
    try:
        if kind == "input":
            n = _winmm.waveInGetNumDevs()
            for i in range(n):
                caps = WAVEINCAPSW()
                if _winmm.waveInGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == MMSYSERR_NOERROR:
                    out.append((i, caps.szPname))
        else:
            n = _winmm.waveOutGetNumDevs()
            for i in range(n):
                caps = WAVEOUTCAPSW()
                if _winmm.waveOutGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == MMSYSERR_NOERROR:
                    out.append((i, caps.szPname))
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- 注册表全量端点
PKEY_FRIENDLY = "{a45c254e-df1c-4efd-8020-67d146a850e0},2"
PKEY_DESC = "{b3f8fa53-0004-438e-9003-51a46e139bfc},6"
# DeviceState 低字节（高字节是标志掩码）
STATE_MAP = {1: "在线", 2: "已禁用", 4: "未插入", 8: "未插入"}


def _state_text(raw):
    return STATE_MAP.get(raw & 0xFF, f"状态{raw & 0xFF}")


def _is_online(raw):
    return (raw & 0xFF) == 1


def registry_endpoints(kind="input"):
    """返回 [{guid,name,desc,state,online}]，全部端点（含未插入/禁用）。"""
    section = "Capture" if kind == "input" else "Render"
    base = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\{section}"
    out = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base)
    except Exception:
        return out
    i = 0
    while True:
        try:
            guid = winreg.EnumKey(root, i)
            i += 1
        except OSError:
            break
        try:
            dk = winreg.OpenKey(root, guid)
            raw_state = winreg.QueryValueEx(dk, "DeviceState")[0]
            name, desc = "", ""
            try:
                pk = winreg.OpenKey(dk, "Properties")
                j = 0
                while True:
                    try:
                        vn, vd, _vt = winreg.EnumValue(pk, j)
                        j += 1
                    except OSError:
                        break
                    if vn == PKEY_FRIENDLY:
                        name = str(vd)
                    elif vn == PKEY_DESC:
                        desc = str(vd)
                winreg.CloseKey(pk)
            except Exception:
                pass
            winreg.CloseKey(dk)
            out.append({"guid": guid, "name": name or desc or guid, "desc": desc,
                        "state": _state_text(raw_state), "online": _is_online(raw_state)})
        except Exception:
            pass
    try:
        winreg.CloseKey(root)
    except Exception:
        pass
    return out


def _norm(s):
    """名称归一化：去括号后缀、去空白、小写，用于模糊匹配 MME <-> 注册表。"""
    s = re.split(r"[（(]", s or "", maxsplit=1)[0]
    return re.sub(r"\s+", "", s).lower()


class AudioDevice:
    def __init__(self, index, name, state, online, guid=""):
        self.index = index          # MME 序号，None=无法直接 open
        self.name = name
        self.state = state
        self.online = online
        self.guid = guid

    @property
    def label(self):
        tag = "" if self.online else f"（{self.state}）"
        idx = f"[{self.index}] " if self.index is not None else "[—] "
        return f"{idx}{self.name}{tag}"

    def __repr__(self):
        return f"AudioDevice({self.label})"


def list_devices(kind="input"):
    """
    合并 MME 序号与注册表全量端点，返回 AudioDevice 列表。
    规则：
      - 在线且能映射到 MME 序号的端点 → 带序号、可打开
      - 其余端点（未插入/禁用/无法映射）→ index=None，标注状态，插上后重启软件即可用
      - 按"可打开优先、在线优先"排序，方便下拉框默认选中可用设备
    """
    mme = mme_devices(kind)
    regs = registry_endpoints(kind)
    devices = []
    used_mme = set()

    # 先给每个在线注册表端点尝试匹配 MME 序号
    for ep in regs:
        idx = None
        if ep["online"]:
            key = _norm(ep["name"])
            for mi, mname in mme:
                if mi in used_mme:
                    continue
                mk = _norm(mname)
                if key and (key == mk or key in mk or mk in key):
                    idx = mi
                    used_mme.add(mi)
                    break
        devices.append(AudioDevice(idx, ep["name"], ep["state"], ep["online"], ep["guid"]))

    # MME 里没被匹配上的（在线但注册表名字对不上）也列出来，保证可打开设备不丢
    for mi, mname in mme:
        if mi not in used_mme:
            devices.append(AudioDevice(mi, mname, "在线", True, ""))

    # 排序：有 MME 序号（可打开）优先，其次在线，再按名称
    devices.sort(key=lambda d: (d.index is None, not d.online, d.name))
    return devices


def pick_index(label_or_device, kind="input"):
    """从下拉框文本或 AudioDevice 里取出 MME 序号；取不到返回 None。"""
    if isinstance(label_or_device, AudioDevice):
        return label_or_device.index
    s = str(label_or_device)
    m = re.match(r"\[(\d+)\]", s)
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------- dshow 音频设备（ffmpeg 采集名）
# 关键：MME/waveIn 序号与名称 ≠ dshow 采集名。USB 声卡在 MME 里常显示为"麦克风阵列"，
# 而 ffmpeg -f dshow -i audio= 需要的是 dshow 原名（如 "麦克风 (3- USB Audio CODEC )"）。
# 声卡转发必须以 dshow 名为准，否则 USB 声卡选不中/采集不到，因此单独走 ffmpeg 枚举。
_DSHOW_CACHE = {"ts": 0.0, "data": [], "ffmpeg": ""}
_DSHOW_TTL = 5.0          # 秒；下拉刷新时传 refresh=True 跳过缓存


def find_ffmpeg_exe():
    """定位 ffmpeg.exe：优先 PATH，其次与 av_server 相同的常见目录。"""
    cached = _DSHOW_CACHE.get("ffmpeg")
    if cached and os.path.isfile(cached):
        return cached
    try:
        from shutil import which
        p = which("ffmpeg")
        if p:
            _DSHOW_CACHE["ffmpeg"] = p
            return p
    except Exception:
        pass
    try:
        import av_server
        p = av_server.find_ffmpeg()
        if p and os.path.isfile(p):
            _DSHOW_CACHE["ffmpeg"] = p
            return p
    except Exception:
        pass
    return ""


def dshow_audio_devices(ffmpeg=None, timeout=8.0, refresh=False):
    """枚举 ffmpeg dshow 可采集的音频设备，返回 [{name,label,kind}, ...]。

    name 是可直接用于 `-f dshow -i audio=<name>` 的原名（含 USB 声卡）。
    refresh=True 强制重新枚举（配合界面"刷新"按钮）。ffmpeg 缺失或枚举失败时
    返回空列表，由调用方给出明确提示，不静默降级成 MME 名（那会选错设备）。
    """
    import subprocess
    import time as _time
    now = _time.time()
    if not refresh and _DSHOW_CACHE["data"] and (now - _DSHOW_CACHE["ts"]) < _DSHOW_TTL:
        return list(_DSHOW_CACHE["data"])
    ff = ffmpeg or find_ffmpeg_exe()
    if not ff:
        return []
    flags = 0x08000000 if os.name == "nt" else 0     # CREATE_NO_WINDOW
    try:
        p = subprocess.run([ff, "-hide_banner", "-list_devices", "true",
                            "-f", "dshow", "-i", "dummy"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, creationflags=flags)
        txt = (p.stderr or b"").decode("utf-8", "replace")
        txt += "\n" + (p.stdout or b"").decode("utf-8", "replace")
    except Exception:
        return []
    # ffmpeg 输出形如: [in#0 @ 0000] "麦克风 (3- USB Audio CODEC )" (audio)
    found, seen = [], set()
    for m in re.finditer(r'"([^"]+)"\s*\((audio|video|none)\)', txt):
        name, kind = m.group(1).strip(), m.group(2)
        if kind != "audio" or not name or name in seen:
            continue
        # 过滤明显的视频伪设备（个别驱动把摄像头麦克风标成 none，这里只收 audio，天然避开）
        seen.add(name)
        found.append({"name": name, "label": name, "kind": "audio"})
    _DSHOW_CACHE["ts"] = now
    _DSHOW_CACHE["data"] = found
    return list(found)


# ---------------------------------------------------------------- 自测
if __name__ == "__main__":
    for kind, label in (("input", "输入"), ("output", "输出")):
        ds = list_devices(kind)
        usable = [d for d in ds if d.index is not None]
        print(f"=== {label} 共 {len(ds)} 个端点，可打开 {len(usable)} 个 ===")
        for d in ds[:25]:
            print("  " + d.label)
        print()
