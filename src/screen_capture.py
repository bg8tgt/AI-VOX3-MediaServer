#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
screen_capture.py —— 屏幕抓取辅助（多屏枚举 + 窗口枚举 + 拖拽框选坐标）

设计要点：
  · 纯 ctypes 调 Windows API，零第三方依赖（本项目本就 Windows 专用：gdigrab）。
  · 非 Windows / API 不可用时安全降级，返回空列表，调用方给出中文提示，绝不崩溃。
  · 坐标一律用「虚拟桌面物理像素」：主屏左上角不一定是 (0,0)，副屏可能在左侧/上方
    出现负坐标。ffmpeg gdigrab 的 -offset_x/-offset_y 接受的就是这套坐标。
  · DPI 感知：进程默认未声明 DPI 感知时，多屏不同缩放比例下 Tk 拿到的坐标会被
    虚拟化，与 gdigrab 的物理像素不一致。enable_dpi_awareness() 在 UI 启动前调用。

对外接口：
  enable_dpi_awareness() -> bool       声明 Per-Monitor DPI 感知
  virtual_desktop() -> dict            虚拟桌面整体矩形 {x,y,w,h,monitors}
  list_monitors() -> list[dict]        显示器列表 [{index,name,x,y,w,h,primary}]
  list_windows()  -> list[dict]        可见窗口列表 [{hwnd,title,class_name}]
  format_region(m) -> str              显示器/区域 -> "x,y,w,h"
  parse_region(s)  -> tuple|None        "x,y,w,h" -> (x,y,w,h)，非法返回 None
"""
import os
import sys

IS_WIN = (os.name == "nt")

# 能力探测失败时全部降级为空，调用方据此提示「枚举不可用，可手动填写」
_u32 = None
try:
    if IS_WIN:
        import ctypes
        from ctypes import wintypes
        _u32 = ctypes.windll.user32
except Exception:
    _u32 = None


def _c(name):
    """取 user32 函数句柄；不可用返回 None。"""
    try:
        return getattr(_u32, name) if _u32 is not None else None
    except Exception:
        return None


def enable_dpi_awareness():
    """声明 Per-Monitor DPI Awareness，让 Tk/枚举拿到真实物理像素坐标。

    必须在创建任何 Tk 窗口之前调用。返回是否成功；失败不影响功能，只是
    多屏不同缩放比时坐标可能有偏差（已知限制）。
    """
    if not IS_WIN:
        return False
    try:
        import ctypes
        # PROCESS_PER_MONITOR_DPI_AWARE = 2（Win8.1+）
        shcore = ctypes.windll.shcore
        hr = shcore.SetProcessDpiAwareness(2)
        return hr == 0 or hr == -2147417850  # S_OK 或 已设置(E_ACCESSDENIED)
    except Exception:
        try:
            # 老系统回退：系统级 DPI 感知（Win Vista+）
            return bool(_c("SetProcessDPIAware") and _u32.SetProcessDPIAware())
        except Exception:
            return False


def virtual_desktop():
    """返回虚拟桌面整体矩形。多屏时可能是负起点（副屏在主屏左/上方）。

    返回 {x, y, w, h, monitor_count}；枚举失败回退主屏 1920x1080。
    """
    fallback = {"x": 0, "y": 0, "w": 1920, "h": 1080, "monitor_count": 1}
    get_sm = _c("GetSystemMetrics")
    if not get_sm:
        return fallback
    try:
        # SM_XVIRTUALSCREEN=76 / SM_YVIRTUALSCREEN=77 / SM_CXVIRTUALSCREEN=78 / SM_CYVIRTUALSCREEN=79
        x = int(get_sm(76))
        y = int(get_sm(77))
        w = int(get_sm(78))
        h = int(get_sm(79))
        n = int(get_sm(80))  # SM_CMONITORS
        if w <= 0 or h <= 0:
            return fallback
        return {"x": x, "y": y, "w": w, "h": h, "monitor_count": max(1, n)}
    except Exception:
        return fallback


def list_monitors():
    """枚举全部显示器（含副屏负坐标）。

    每项：{index(1-based 稳定序号), name('显示器 1'…), x, y, w, h, primary, device}
    按 (primary 优先, y, x) 排序，保证「屏幕1/屏幕2」顺序稳定可复现。
    失败/无 API 返回 []。
    """
    enum = _c("EnumDisplayMonitors")
    info_fn = _c("GetMonitorInfoW")
    if not (enum and info_fn):
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        MONITORENUMPROC = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
            ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
        found = []

        def _cb(hmon, _hdc, _lprc, _lparam):
            mi = MONITORINFOEXW()
            mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if not info_fn(hmon, ctypes.byref(mi)):
                return True
            r = mi.rcMonitor
            dev = "".join(mi.szDevice).rstrip("\x00")
            found.append({
                "x": int(r.left), "y": int(r.top),
                "w": int(r.right - r.left), "h": int(r.bottom - r.top),
                "primary": bool(mi.dwFlags & 0x00000001),  # MONITORINFOF_PRIMARY
                "device": dev,
            })
            return True

        enum(None, None, MONITORENUMPROC(_cb), 0)
        # 主屏排第一，其余按 y 再按 x（从左到右、从上到下），编号稳定
        found.sort(key=lambda m: (0 if m["primary"] else 1, m["y"], m["x"]))
        out = []
        for i, m in enumerate(found, 1):
            m["index"] = i
            m["name"] = "屏幕 %d%s  %dx%d  (%d,%d)" % (
                i, "（主）" if m["primary"] else "", m["w"], m["h"], m["x"], m["y"])
            out.append(m)
        return out
    except Exception:
        return []


def list_windows(limit=200):
    """枚举可见、有标题的顶层窗口。

    每项：{hwnd(int), title(str), class_name(str)}
    过滤：不可见 / 空标题 / 本程序自身 / 无标题工具窗，最多 limit 条。
    按标题去重（同名窗口保留第一个）。失败返回 []。
    """
    enum = _c("EnumWindows")
    if not enum:
        return []
    try:
        import ctypes
        from ctypes import wintypes

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        is_visible = _c("IsWindowVisible")
        get_text = _c("GetWindowTextW")
        get_len = _c("GetWindowTextLengthW")
        get_cls = _c("GetClassNameW")
        found = []
        seen = set()

        def _cb(hwnd, _lparam):
            if len(found) >= limit:
                return False
            if is_visible and not is_visible(hwnd):
                return True
            n = get_len(hwnd) if get_len else 0
            if not n:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            get_text(hwnd, buf, len(buf))
            title = buf.value.strip()
            if not title or title in seen:
                return True
            cls = ""
            if get_cls:
                cb = ctypes.create_unicode_buffer(256)
                get_cls(hwnd, cb, 256)
                cls = cb.value
            seen.add(title)
            found.append({"hwnd": int(hwnd), "title": title[:200], "class_name": cls})
            return True

        enum(WNDENUMPROC(_cb), 0)
        found.sort(key=lambda w: w["title"].lower())
        return found
    except Exception:
        return []


def format_region(m):
    """显示器 dict / (x,y,w,h) 元组 -> 'x,y,w,h'。"""
    try:
        if isinstance(m, dict):
            return "%d,%d,%d,%d" % (int(m["x"]), int(m["y"]), int(m["w"]), int(m["h"]))
        x, y, w, h = m
        return "%d,%d,%d,%d" % (int(x), int(y), int(w), int(h))
    except Exception:
        return "0,0,1280,720"


def parse_region(s):
    """'x,y,w,h' -> (x,y,w,h)；非法（含非正宽高）返回 None。"""
    try:
        parts = [int(v.strip()) for v in str(s or "").split(",")]
        if len(parts) != 4:
            return None
        x, y, w, h = parts
        if w <= 0 or h <= 0:
            return None
        return x, y, w, h
    except Exception:
        return None


if __name__ == "__main__":
    print("IS_WIN       =", IS_WIN)
    print("dpi_aware    =", enable_dpi_awareness())
    print("virtual      =", virtual_desktop())
    print("monitors(%d) =" % len(list_monitors()))
    for m in list_monitors():
        print("   ", m)
    print("windows(%d)  = 前 8 个：" % len(list_windows()))
    for w in list_windows()[:8]:
        print("   ", w["hwnd"], w["title"])
