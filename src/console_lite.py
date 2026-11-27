#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""console_lite.py —— AI-VOX3 流媒体服务器 v10.3 控制台

设计目标（相对 console_v7 的 14 页复杂导航）：
  1. 统计在上：顶部实时统计仪表盘（大数字卡片），下方才是功能操作区；
  2. 功能在下：7 个分区 —— ① 统计大屏 ② 输入源 ③ 通道与输出 ④ 转发矩阵
     ⑤ WEB 管理 ⑥ 地址与拉流 ⑦ 系统与日志，仍保持一屏一功能、简洁直观；
  3. 核心能力真实可用：7 类来源（test/capture/screen/camera/ndi/url/relay）+
     多通道组播 + 单播同步输出 + 主备切换 + 场景向导 + WEB 管理 + 可视化大屏。

实现约束：
  - 纯标准库 tkinter，所有样式来自 ui_theme（th）；
  - 只做「逻辑渲染 UI」分层：后端引擎全部复用 zlm_server，不重写；
  - 大屏/矩阵直接复用项目现成组件 dashboard_view.DashboardView / matrix_view.MatrixView；
  - 所有状态封装在 App / Dialog 类中，无模块级全局可变状态；
  - 每个按钮操作都 try/except，单按钮异常绝不拖垮整个界面。
"""
import base64
import os
import queue
import shutil
import socket
import subprocess
import threading
import time
import webbrowser
import tkinter as tk
from tkinter import ttk, messagebox

import ui_theme as th
import zlm_server as Z
import camera_presets as CP
import autodetect as AD
import dashboard_view as DV
import matrix_view as MV
import profiles as PF
import screen_capture as SC
try:
    import audio_devices as AUDEV          # v10：dshow 音频设备枚举（含 USB 声卡）
except Exception:
    AUDEV = None

# 多屏不同缩放比时，必须让 Tk 与 gdigrab 用同一套物理像素坐标。
# 在任何 Tk 窗口创建前声明（模块导入阶段），失败也不影响单屏/同缩放场景。
SC.enable_dpi_awareness()

# ---------------------------------------------------------------- 常量（只读）
REFRESH_MS = 1500                 # 统计仪表盘刷新周期
LOG_KEEP = 2000                   # 日志框最多保留行数

# 来源类型 -> 中文名（与 sources.SOURCE_TYPES 一致）
TYPE_LABELS = {
    "test": "测试源", "capture": "本地采集", "screen": "屏幕抓取",
    "camera": "网络摄像头", "ndi": "NDI", "url": "网络拉流", "relay": "级联",
    "soundcard": "声卡采集",
}
TYPE_CHOICES = ["%s  %s" % (k, v) for k, v in TYPE_LABELS.items()]
HEALTH_CN = {"online": "在线", "offline": "离线", "unknown": "未知"}
HEALTH_COLOR = {"online": th.GREEN, "offline": th.RED, "unknown": th.FG_MUTED}

# 输出协议 -> 中文名（与 profiles.ALL_OUTPUTS 一致）
OUTPUT_LABELS = [
    ("multicast", "组播"), ("unicast", "单播"), ("flv", "HTTP-FLV"),
    ("hls", "HLS"), ("rtmp", "RTMP"), ("srt", "SRT"),
    ("ndi", "NDI"), ("record", "录制"),
]

# 格式/封装下拉：默认按来源类型自动选中，无需手动填写
FORMAT_CHOICES = ("auto", "lavfi", "dshow", "gdigrab", "v4l2", "rtsp", "rtsps",
                  "hikvision", "dahua", "onvif", "ndi", "srt", "flv", "ts", "file")
FORMAT_DEFAULTS = {
    "test": "lavfi", "capture": "dshow", "screen": "gdigrab",
    "camera": "hikvision", "ndi": "ndi", "url": "rtsp", "relay": "rtsp",
    "soundcard": "dshow",
}
# 摄像头协议自动识别的尝试顺序（命中即停；RTSP OPTIONS 通即可，认证交给 ffmpeg）
DETECT_BRANDS = ("hikvision", "dahua", "uniview", "tplink",
                 "axis", "samsung", "honeywell", "bosch")

# 来源「按类型动态字段」规格：(归属, 字段名, 中文标签, 默认值, 是否整数)
# 归属 top = 来源顶层字段；cfg = 来源 cfg 片段（后端 _source_to_cfg 会合并进通道 cfg）
SOURCE_FIELDS = {
    "test": [
        ("cfg", "width", "宽度 width", "1280", True),
        ("cfg", "height", "高度 height", "720", True),
        ("cfg", "fps", "帧率 fps", "25", True),
        ("cfg", "vbitrate", "视频码率 kbps", "2000", True),
    ],
    "capture": [
        ("top", "device", "采集卡名称(device)", "", False),
        ("cfg", "vdevice", "视频设备(dshow 名)", "", False),
        ("cfg", "mic", "麦克风设备", "", False),
    ],
    "screen": [
        ("cfg", "screen_mode", "抓屏模式 desktop/window/region", "desktop", False),
        ("cfg", "screen_region", "区域 x,y,w,h", "0,0,1280,720", False),
        ("cfg", "screen_audio", "音频 none/system/loopback", "none", False),
        ("cfg", "window_title", "窗口标题(window 模式)", "", False),
    ],
    "camera": [
        ("top", "url", "RTSP 地址（可直接填）", "", False),
        ("cfg", "brand", "品牌", "hikvision", False),
        ("cfg", "ip", "摄像头 IP", "", False),
        ("cfg", "user", "用户名", "admin", False),
        ("cfg", "pwd", "密码", "", False),
        ("cfg", "rtsp_port", "RTSP 端口", "554", True),
        ("cfg", "channel", "通道号", "1", True),
        ("cfg", "stream_type", "码流 main/sub", "main", False),
    ],
    "ndi": [
        ("top", "device", "NDI 设备名", "", False),
        ("cfg", "ndi_device", "NDI 设备名(cfg)", "", False),
        ("cfg", "ndi_audio", "NDI 音频名", "", False),
    ],
    "url": [
        ("top", "url", "拉流地址 rtsp/rtmp/http/udp", "", False),
    ],
    "relay": [
        ("top", "url", "上游通道 key 或 URL", "", False),
    ],
    "soundcard": [
        ("cfg", "width", "宽度 width", "1280", True),
        ("cfg", "height", "高度 height", "720", True),
        ("cfg", "fps", "帧率 fps", "25", True),
    ],
}

# v10：声卡采集/共用模式。off/mix/only/auto 对所有来源类型通用。
SOUNDCARD_MODES = (
    ("off", "仅源音（不采集声卡）"),
    ("mix", "混音：源音 + 声卡"),
    ("only", "仅声卡音"),
    ("auto", "自动：源有音用源音，无音用声卡"),
)

PAGES = [
    ("dashboard", "① 统计大屏"),
    ("sources", "② 输入源"),
    ("channels", "③ 通道与输出"),
    ("matrix", "④ 转发矩阵"),
    ("web", "⑤ WEB 管理"),
    ("addresses", "⑥ 地址与拉流"),
    ("system", "⑦ 系统与日志"),
]


# ---------------------------------------------------------------- 小工具
def _find_ffplay():
    """统一走 av_server.find_ffplay：程序目录 → ffmpeg 同目录 → PATH。

    v10.3：安装包把 ffplay.exe 与 ffmpeg.exe 一起释放到程序目录，
    所以不能再只看 PATH（换机安装后 PATH 里没有 ffplay）。
    """
    try:
        p = Z.find_ffplay(Z.find_ffmpeg())
        if p:
            return p
    except Exception:
        pass
    name = "ffplay.exe" if os.name == "nt" else "ffplay"
    try:
        for base in Z.app_dirs():
            c = os.path.join(base, name)
            if os.path.isfile(c):
                return c
    except Exception:
        pass
    return shutil.which("ffplay") or ""


def _find_vlc():
    """VLC 常见安装位置 / PATH。返回绝对路径或空串。"""
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pfx = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    cands = [shutil.which("vlc"),
             os.path.join(pf, "VideoLAN", "VLC", "vlc.exe"),
             os.path.join(pfx, "VideoLAN", "VLC", "vlc.exe")]
    for p in cands:
        if p and os.path.isfile(p):
            return p
    return ""


def _ch_key(cfg):
    """通道唯一键：app/stream。"""
    return "%s/%s" % (cfg.get("app", "live"), cfg.get("stream", "?"))


def _type_of(choice):
    """从 combobox 的「test  测试源」文本取回类型 key。"""
    return str(choice).strip().split()[0] if str(choice).strip() else "test"


def _as_int(text, default):
    try:
        return int(str(text).strip() or default)
    except Exception:
        return default


# 各品牌在 RTSP 响应头里常见的特征串（用于自动识别，避免"首个品牌必命中"）
_RTSP_BRAND_HINTS = {
    "hikvision": ("hikvision", "isapi", "hik"),
    "dahua": ("dahua",),
    "uniview": ("uniview", "universal"),
    "tplink": ("tplink", "tp-link"),
    "axis": ("axis communications", "axis"),
    "samsung": ("samsung", "hanwha"),
    "honeywell": ("honeywell",),
    "bosch": ("bosch",),
}


def _rtsp_brand_match(url, brand, timeout=0.8):
    """RTSP OPTIONS 探测。返回 (等级, 描述)：2=命中厂商特征，1=有效RTSP响应，0=失败。

    严格校验响应首行必须是 RTSP/1.0，避免把任意 TCP 服务误判成摄像头。
    """
    try:
        from urllib.parse import urlparse
        u = urlparse(url)
        host = u.hostname
        if not host:
            return 0, "URL 无主机"
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        s = socket.create_connection((host, u.port or 554), timeout=timeout)
        s.settimeout(timeout)
        s.sendall(("OPTIONS %s RTSP/1.0\r\nCSeq: 1\r\n"
                   "User-Agent: AI-VOX3-Probe\r\n\r\n" % path).encode("ascii", "replace"))
        raw = s.recv(4096).decode("utf-8", "replace")
        s.close()
        lines = raw.splitlines()
        if not lines or not lines[0].strip().startswith("RTSP/1.0"):
            return 0, "非 RTSP 响应"
        code = lines[0].strip()
        low = raw.lower()
        if any(h in low for h in _RTSP_BRAND_HINTS.get(brand, ())):
            return 2, code + " · 厂商特征"
        return 1, code
    except Exception as e:
        return 0, "%s: %s" % (type(e).__name__, e)


def _make_tree(parent, columns, headings, widths, height=10):
    """统一创建深色 Treeview + 纵向滚动条，返回 (tree, container)。"""
    container = tk.Frame(parent, bg=th.BG)
    tree = ttk.Treeview(container, columns=columns, show="headings", height=height)
    for col, head, width in zip(columns, headings, widths):
        tree.heading(col, text=head)
        tree.column(col, width=width, anchor="w", stretch=True)
    vsb = ttk.Scrollbar(container, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=vsb.set)
    tree.pack(side="left", fill="both", expand=True)
    vsb.pack(side="right", fill="y")
    return tree, container


class StatCard:
    """顶部大数字卡片：一个数字 + 一行说明。仅渲染，不含逻辑。"""

    def __init__(self, parent, caption, color=th.CYAN):
        self.frame = tk.Frame(parent, bg=th.BG_CARD,
                              highlightbackground=th.BORDER, highlightthickness=1)
        accent = tk.Frame(self.frame, bg=color, height=3)
        accent.pack(fill="x")
        accent.pack_propagate(False)
        self.var = tk.StringVar(value="0")
        tk.Label(self.frame, textvariable=self.var, bg=th.BG_CARD, fg=color,
                 font=("Consolas", 20, "bold")).pack(pady=(8, 0))
        tk.Label(self.frame, text=caption, bg=th.BG_CARD, fg=th.FG_MUTED,
                 font=th.UI_FONT).pack(pady=(0, 8))
        self.frame.pack(side="left", fill="both", expand=True, padx=(0, 8))

    def set(self, value):
        self.var.set(str(value))


# ---------------------------------------------------------------- 来源编辑弹窗
class SourceDialog(tk.Toplevel):
    """新增/编辑来源。按类型动态切换字段（单一事实来源 = SOURCE_FIELDS）。"""

    def __init__(self, app, source=None):
        super().__init__(app.root)
        self.app = app
        self.source = source
        self.title("编辑来源" if source else "新增来源")
        self.configure(bg=th.BG)
        # 允许缩放：camera/screen + 附加声卡组合内容较高，固定 620 会截断底部
        # 字段与保存按钮。放开缩放并加大初始高度，宽度方向列已设 weight=1 不会挤没输入框。
        self.resizable(True, True)
        self.transient(app.root)
        self.grab_set()
        self.geometry("600x720+220+80")
        self.minsize(560, 560)

        top = th.card(self, "基本信息")
        top.pack(fill="x", padx=12, pady=(12, 6))
        init_type = _type_of(self._initial_type_choice())
        init_fmt = (source or {}).get("format", "") or FORMAT_DEFAULTS.get(init_type, "auto")
        self._fmt_user_changed = False
        # 已有来源的自定义格式也放进下拉，保证编辑时可回显
        self._fmt_choices = tuple([init_fmt] + [c for c in FORMAT_CHOICES if c != init_fmt])
        self.vars = {
            "name": tk.StringVar(value=(source or {}).get("name", "")),
            "type": tk.StringVar(value=self._initial_type_choice()),
            "format": tk.StringVar(value=init_fmt),
            "enabled": tk.BooleanVar(value=bool((source or {}).get("enabled", True))),
            "tags": tk.StringVar(value=",".join((source or {}).get("tags", []))),
        }
        rows = [("名称", "name"), ("类型", "type"), ("格式/封装", "format"),
                ("标签(逗号分隔)", "tags")]
        for r, (label, key) in enumerate(rows):
            ttk.Label(top, text=label, style="Card.TLabel").grid(row=r, column=0, sticky="w", pady=3)
            if key == "type":
                cb = ttk.Combobox(top, textvariable=self.vars[key], values=TYPE_CHOICES,
                                  state="readonly", width=30)
                cb.grid(row=r, column=1, sticky="ew", pady=3)
                cb.bind("<<ComboboxSelected>>", lambda e: self._on_type_changed())
            elif key == "format":
                # 格式/封装默认随类型自动选择，用户也可下拉改，无需手填
                fc = ttk.Combobox(top, textvariable=self.vars[key],
                                  values=self._fmt_choices, width=34)
                fc.grid(row=r, column=1, sticky="ew", pady=3)
                fc.bind("<<ComboboxSelected>>",
                        lambda e: setattr(self, "_fmt_user_changed", True))
            else:
                ttk.Entry(top, textvariable=self.vars[key], width=36).grid(
                    row=r, column=1, sticky="ew", pady=3)
        ttk.Checkbutton(top, text="启用该来源", variable=self.vars["enabled"]).grid(
            row=len(rows), column=1, sticky="w", pady=3)
        top.columnconfigure(1, weight=1)

        self.dyn_card = th.card(self, "类型参数")
        self.dyn_card.pack(fill="both", expand=True, padx=12, pady=6)
        self.dyn_vars = {}
        self._build_dynamic()

        btns = tk.Frame(self, bg=th.BG)
        btns.pack(fill="x", padx=12, pady=(0, 12))
        ttk.Button(btns, text="保存", style="Accent.TButton",
                   command=self._save).pack(side="right", padx=(8, 0))
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right")

    # ---- 内部渲染
    def _initial_type_choice(self):
        t = (self.source or {}).get("type", "test")
        label = TYPE_LABELS.get(t, t)
        return "%s  %s" % (t, label)

    def _on_type_changed(self):
        """切换来源类型：格式/封装默认随类型变（用户手动改过则保留）。"""
        t = _type_of(self.vars["type"].get())
        if not self._fmt_user_changed:
            self.vars["format"].set(FORMAT_DEFAULTS.get(t, "auto"))
        self._build_dynamic()

    def _build_dynamic(self):
        """类型变化时重建参数区（逻辑按类型渲染，字段清单唯一来源 SOURCE_FIELDS）。"""
        for w in list(self.dyn_card.winfo_children()):
            w.destroy()
        self.dyn_vars = {}
        t = _type_of(self.vars["type"].get())
        if t == "camera":
            # 摄像头：协议自动识别，主界面只需 IP / 账号 / 密码
            self._build_camera_panel()
            return
        if t == "screen":
            # 屏幕抓取：多屏选择 + 拖拽框选 + 程序窗口选择（v8.8）
            self._build_screen_panel()
            return
        if t == "soundcard":
            # 声卡采集：选择 dshow 音频设备（含 USB 声卡），独立成源
            self._build_soundcard_source_panel()
            return
        specs = SOURCE_FIELDS.get(t, [])
        if not specs:
            ttk.Label(self.dyn_card, text="（该类型无需额外参数）",
                      style="MutedCard.TLabel").pack(anchor="w")
            return
        src = self.source or {}
        top_vals, cfg_vals = src, (src.get("cfg") or {})
        for i, (sec, key, label, default, is_int) in enumerate(specs):
            ttk.Label(self.dyn_card, text=label, style="Card.TLabel").grid(
                row=i, column=0, sticky="w", pady=3, padx=(4, 8))
            if sec == "top":
                initial = str(top_vals.get(key, default))
            else:
                initial = str(cfg_vals.get(key, default))
            var = tk.StringVar(value=initial if initial else default)
            self.dyn_vars[key] = var
            ttk.Entry(self.dyn_card, textvariable=var, width=34).grid(
                row=i, column=1, sticky="ew", pady=3)
        # v10：所有来源都可在下方叠加"附加声卡"（含 USB 声卡）
        self._build_soundcard_shared(len(specs))
        self.dyn_card.columnconfigure(1, weight=1)

    # ---- v10 声卡：公共 UI 组件 ------------------------------------------------
    def _dshow_audio_names(self, refresh=False):
        """返回 dshow 音频设备名列表（含 USB 声卡）；失败返回空列表。"""
        if AUDEV is None:
            return []
        try:
            return [d["name"] for d in AUDEV.dshow_audio_devices(refresh=refresh)]
        except Exception:
            return []

    def _build_soundcard_shared(self, start_row):
        """给任意来源追加"附加声卡"区：设备下拉 + 模式下拉 + 刷新按钮。
        occur: 写入 dyn_vars['soundcard'] / ['soundcard_mode']，由 _save 收集到 cfg。
        """
        cfg = dict((self.source or {}).get("cfg") or {})
        self.dyn_vars["soundcard"] = tk.StringVar(
            value=str(cfg.get("soundcard", "") or ""))
        mode = str(cfg.get("soundcard_mode", "off") or "off")
        if mode not in dict(SOUNDCARD_MODES):
            mode = "off"
        self.dyn_vars["soundcard_mode"] = tk.StringVar(value=dict(SOUNDCARD_MODES)[mode])
        r = start_row + 1
        ttk.Label(self.dyn_card, text="── 附加声卡（可与其它源共用）──",
                  style="MutedCard.TLabel").grid(
            row=r, column=0, columnspan=3, sticky="w", pady=(10, 2), padx=4)
        r += 1
        ttk.Label(self.dyn_card, text="声卡设备", style="Card.TLabel").grid(
            row=r, column=0, sticky="w", pady=3, padx=(4, 8))
        names = self._dshow_audio_names()
        cur = self.dyn_vars["soundcard"].get()
        vals = (["（无）"] if not cur else [cur] + ["（无）"]) + [
            n for n in names if n != cur]
        self.sc_shared_dev_cb = ttk.Combobox(
            self.dyn_card, textvariable=self.dyn_vars["soundcard"],
            values=vals, width=42)
        self.sc_shared_dev_cb.grid(row=r, column=1, sticky="ew", pady=3)
        ttk.Button(self.dyn_card, text="刷新", width=6,
                   command=self._on_refresh_soundcard).grid(row=r, column=2, padx=(4, 2))
        r += 1
        ttk.Label(self.dyn_card, text="使用模式", style="Card.TLabel").grid(
            row=r, column=0, sticky="w", pady=3, padx=(4, 8))
        mode_cb = ttk.Combobox(
            self.dyn_card, textvariable=self.dyn_vars["soundcard_mode"],
            values=[lab for _k, lab in SOUNDCARD_MODES], state="readonly", width=40)
        mode_cb.grid(row=r, column=1, sticky="ew", pady=3)
        # 说明文字独占下一整行：绝不能占 column=2，否则列宽(411px)会把
        # column=1（所有输入框所在列）在固定宽度对话框里挤成 0 宽导致输入框不可见。
        ttk.Label(self.dyn_card,
                  text="模式说明：off=不采集；mix=源音+声卡；only=仅声卡；auto=有源音用源音否则声卡",
                  style="MutedCard.TLabel").grid(
            row=r + 1, column=0, columnspan=3, sticky="w", padx=4, pady=(0, 4))
        self.dyn_card.columnconfigure(1, weight=1)
        self._sc_mode_cb = mode_cb
        self._sc_mode_keys = [k for k, _lab in SOUNDCARD_MODES]

    def _on_refresh_soundcard(self):
        names = self._dshow_audio_names(refresh=True)
        cb = getattr(self, "sc_shared_dev_cb", None) or getattr(self, "sc_src_dev_cb", None)
        if cb is not None:
            cur = ""
            for v in (self.dyn_vars.get("soundcard") or tk.StringVar()).get(),:
                cur = v
            vals = (["（无）", cur] if cur else ["（无）"]) + [n for n in names if n != cur]
            cb["values"] = vals
        try:
            if hasattr(self, "status_var"):
                self.status_var.set("声卡列表已刷新：%d 个设备（含 USB 声卡）" % len(names))
            elif hasattr(self, "app"):
                self.app.log("[UI] 声卡列表已刷新：%d 个设备" % len(names))
        except Exception:
            pass

    # ---- 声卡专用来源面板 ------------------------------------------------------
    def _build_soundcard_source_panel(self):
        cfg = dict((self.source or {}).get("cfg") or {})
        src = self.source or {}
        # 声卡设备名优先取 cfg.soundcard，其次取顶层 device
        cur = str(cfg.get("soundcard", "") or src.get("device", "") or "")
        mode = str(cfg.get("soundcard_mode", "only") or "only")
        if mode not in dict(SOUNDCARD_MODES):
            mode = "only"
        self.dyn_vars["soundcard"] = tk.StringVar(value=cur)
        self.dyn_vars["soundcard_mode"] = tk.StringVar(value=dict(SOUNDCARD_MODES)[mode])

        ttk.Label(self.dyn_card, text="声卡设备（USB 声卡请在列表中选择）",
                  style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=3, padx=(4, 8))
        names = self._dshow_audio_names()
        vals = (["（无）", cur] if cur else ["（无）"]) + [n for n in names if n != cur]
        self.sc_src_dev_cb = ttk.Combobox(
            self.dyn_card, textvariable=self.dyn_vars["soundcard"],
            values=vals, width=46)
        self.sc_src_dev_cb.grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Button(self.dyn_card, text="刷新", width=6,
                   command=self._on_refresh_soundcard).grid(row=0, column=2, padx=(4, 2))

        ttk.Label(self.dyn_card, text="使用模式", style="Card.TLabel").grid(
            row=1, column=0, sticky="w", pady=3, padx=(4, 8))
        ttk.Combobox(self.dyn_card, textvariable=self.dyn_vars["soundcard_mode"],
                     values=[lab for _k, lab in SOUNDCARD_MODES], state="readonly",
                     width=40).grid(row=1, column=1, sticky="ew", pady=3)

        # 垫底视频参数（纯音频源也需输出视频轨，保持 TS 结构一致）
        specs = SOURCE_FIELDS.get("soundcard", [])
        cfg_vals = cfg
        for i, (sec, key, label, default, is_int) in enumerate(specs):
            r = i + 2
            ttk.Label(self.dyn_card, text=label, style="Card.TLabel").grid(
                row=r, column=0, sticky="w", pady=3, padx=(4, 8))
            initial = str(cfg_vals.get(key, default))
            var = tk.StringVar(value=initial if initial else default)
            self.dyn_vars[key] = var
            ttk.Entry(self.dyn_card, textvariable=var, width=14).grid(
                row=r, column=1, sticky="w", pady=3)
        ttk.Label(self.dyn_card, text="声卡为纯音频源：自动生成黑场视频垫底，保证全协议输出可用",
                  style="MutedCard.TLabel").grid(
            row=len(specs) + 2, column=0, columnspan=3, sticky="w", padx=4, pady=(6, 2))
        self.dyn_card.columnconfigure(1, weight=1)

    # ---- 摄像头专用：协议自动识别 + 自动生成 RTSP（只填 IP/账号/密码）
    def _build_camera_panel(self):
        src = self.source or {}
        cfg = dict(src.get("cfg") or {})
        self._brand_keys = list(CP.PRESETS.keys())
        self._brand_labels = CP.brand_list()
        brand = str(cfg.get("brand") or "hikvision")
        if brand not in self._brand_keys:
            brand = "hikvision"
        self.cam_brand_var = tk.StringVar(
            value=self._brand_labels[self._brand_keys.index(brand)])
        self.cam_url_var = tk.StringVar(
            value=str(src.get("url") or cfg.get("camera_url") or ""))
        self.cam_status_var = tk.StringVar(
            value="只需 IP / 账号 / 密码；协议可自动识别")
        # 记录原始值，保存时判断用户是否真的改过，避免覆盖手填 URL
        self._cam_orig = {
            "ip": str(cfg.get("ip", "") or ""),
            "brand": brand,
            "url": str(src.get("url") or cfg.get("camera_url") or ""),
        }

        def field(row, label, key, default, width=34, show=None):
            ttk.Label(self.dyn_card, text=label, style="Card.TLabel").grid(
                row=row, column=0, sticky="w", pady=3, padx=(4, 8))
            val = cfg.get(key, default)
            var = tk.StringVar(value="" if val is None else str(val))
            self.dyn_vars[key] = var
            kw = {"show": show} if show else {}
            ttk.Entry(self.dyn_card, textvariable=var, width=width, **kw).grid(
                row=row, column=1, sticky="ew", pady=3)
            return var

        ttk.Label(self.dyn_card, text="品牌/协议", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", pady=3, padx=(4, 8))
        self.cam_brand_cb = ttk.Combobox(
            self.dyn_card, textvariable=self.cam_brand_var,
            values=self._brand_labels, state="readonly", width=32)
        self.cam_brand_cb.grid(row=0, column=1, sticky="ew", pady=3)
        self.cam_brand_cb.bind("<<ComboboxSelected>>", lambda e: self._on_brand_changed())

        field(1, "摄像头 IP（必填）", "ip", "")
        field(2, "用户名", "user", "admin")
        field(3, "密码", "pwd", "", show="*")

        ttk.Button(self.dyn_card, text="高级参数（通道/码流/端口） ▾",
                   command=self._toggle_cam_adv).grid(row=4, column=1, sticky="w", pady=(4, 2))
        field(5, "通道号", "channel", "1", width=12)
        field(6, "码流 main/sub", "stream_type", "main", width=12)
        field(7, "RTSP 端口", "rtsp_port", "554", width=12)
        self.cam_adv_rows = (5, 6, 7)
        # 默认收起高级参数：直接 grid_remove，不走 toggle（避免状态反转误显示）
        self.cam_adv_shown = False
        for r in self.cam_adv_rows:
            for w in self.dyn_card.grid_slaves(row=r):
                w.grid_remove()

        ttk.Button(self.dyn_card, text="自动识别协议",
                   command=self._auto_detect_camera).grid(
            row=8, column=0, sticky="w", pady=6, padx=4)
        tk.Label(self.dyn_card, textvariable=self.cam_status_var, bg=th.BG_CARD,
                 fg=th.AMBER, font=th.MONO_SM, anchor="w").grid(
            row=8, column=1, sticky="w", pady=6)
        ttk.Label(self.dyn_card, text="RTSP 地址（自定义品牌时手填）",
                  style="MutedCard.TLabel").grid(
            row=9, column=0, columnspan=2, sticky="w", padx=4)
        self.cam_url_entry = tk.Entry(
            self.dyn_card, textvariable=self.cam_url_var, width=52,
            bg=th.BG_ELEV, fg=th.CYAN, relief="flat")
        self.cam_url_entry.grid(
            row=10, column=0, columnspan=2, sticky="ew", padx=4, pady=(0, 4))
        self._on_brand_changed()   # 按当前品牌决定 URL 框只读/可编辑
        self.dyn_card.columnconfigure(1, weight=1)
        # v10：摄像头也可叠加声卡（如 IPC 无音时补 USB 声卡解说）。
        # 必须在面板构建末尾调用，不能放在 _auto_detect_camera 里，
        # 否则用户不点「自动识别」就看不到声卡配置区。
        self._build_soundcard_shared(11)

    def _on_brand_changed(self):
        """选「自定义 RTSP」时开放地址输入框并提示；其它品牌自动生成。"""
        label = self.cam_brand_var.get()
        is_custom = (label in self._brand_labels and
                     self._brand_keys[self._brand_labels.index(label)] == "custom")
        try:
            self.cam_url_entry.configure(state="normal" if is_custom else "readonly")
        except Exception:
            pass
        self.cam_status_var.set(
            "自定义 RTSP：请直接填写完整 rtsp:// 地址"
            if is_custom else "只需 IP / 账号 / 密码；协议可自动识别")

    def _toggle_cam_adv(self):
        self.cam_adv_shown = not getattr(self, "cam_adv_shown", False)
        for r in getattr(self, "cam_adv_rows", ()):
            for w in self.dyn_card.grid_slaves(row=r):
                if self.cam_adv_shown:
                    w.grid()
                else:
                    w.grid_remove()

    def _auto_detect_camera(self):
        """后台线程逐个品牌发 RTSP OPTIONS，命中即回填协议与地址。"""
        ip = self.dyn_vars["ip"].get().strip()
        if not ip:
            messagebox.showwarning("自动识别", "请先填写摄像头 IP", parent=self)
            return
        user = self.dyn_vars["user"].get().strip()
        pwd = self.dyn_vars["pwd"].get().strip()
        ch = _as_int(self.dyn_vars["channel"].get(), 1)
        port = _as_int(self.dyn_vars["rtsp_port"].get(), 554)
        self.cam_status_var.set("识别中…（约 8~15 秒）")
        self.update_idletasks()

        result = {"found": None, "weak": None}
        done = queue.Queue()

        def worker():
            # 逐品牌打分：2=厂商特征命中，1=有效 RTSP 响应但无特征
            for key in DETECT_BRANDS:
                try:
                    url = CP.build_url(key, ip, user, pwd, port=port,
                                       channel=ch, stream="main")
                    level, desc = _rtsp_brand_match(url, key, timeout=0.8)
                    if level == 2:
                        result["found"] = (key, url, desc)
                        break
                    if level == 1 and result["weak"] is None:
                        result["weak"] = (key, url, desc + "（无厂商特征）")
                except Exception:
                    continue
            # 无强特征时退回弱命中；仍无则提示按默认品牌生成
            if result["found"] is None:
                result["found"] = result["weak"]
            done.put(True)   # 只投递信号，Tk 操作全部留给主线程轮询

        def poll():
            try:
                if not self.winfo_exists():
                    return
            except Exception:
                return
            try:
                done.get_nowait()
            except queue.Empty:
                self.after(120, poll)
                return
            self._apply_detect_result(result["found"], ip, user, pwd, ch, port)

        threading.Thread(target=worker, daemon=True).start()
        self.after(120, poll)   # 主线程轮询队列，杜绝跨线程操作 Tk

    def _apply_detect_result(self, found, ip, user, pwd, ch, port):
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        if found:
            key, url, desc = found
            if key in self._brand_keys:
                self.cam_brand_var.set(self._brand_labels[self._brand_keys.index(key)])
            self.cam_url_var.set(url)
            self.cam_status_var.set("识别为 %s（%s）" % (
                CP.PRESETS[key]["name"], desc[:38]))
            try:
                self.app.log("[UI] 摄像头协议识别: %s %s" % (key, desc))
            except Exception:
                pass
        else:
            label = self.cam_brand_var.get()
            key = (self._brand_keys[self._brand_labels.index(label)]
                   if label in self._brand_labels else "hikvision")
            try:
                self.cam_url_var.set(CP.build_url(
                    key, ip, user, pwd, port=port, channel=ch, stream="main"))
            except Exception:
                pass
            self.cam_status_var.set("未自动识别，已按当前品牌生成地址（可切换品牌）")

    # ---- 屏幕抓取专用面板（v8.8：多屏 / 拖拽框选 / 程序窗口）
    def _build_screen_panel(self):
        """screen 类型：模式 + 显示器下拉 + 窗口下拉 + 区域 + 拖拽框选按钮。

        三种模式与后端 _input_args 一致：
          desktop 全屏 / window 按窗口标题 / region 指定虚拟桌面像素区域。
        显示器、窗口列表来自 screen_capture（本地枚举，不经过 HTTP）。
        """
        src = self.source or {}
        cfg = dict(src.get("cfg") or {})
        mode = str(cfg.get("screen_mode", "desktop") or "desktop")
        region = str(cfg.get("screen_region", "0,0,1280,720") or "0,0,1280,720")
        title = str(cfg.get("window_title", "") or "")
        audio = str(cfg.get("screen_audio", "none") or "none")

        # 这些 var 同时被 _save() 按 SOURCE_FIELDS 收集，key 必须与后端字段一致
        self.dyn_vars["screen_mode"] = tk.StringVar(value=mode)
        self.dyn_vars["screen_region"] = tk.StringVar(value=region)
        self.dyn_vars["window_title"] = tk.StringVar(value=title)
        self.dyn_vars["screen_audio"] = tk.StringVar(value=audio)
        self.scr_status_var = tk.StringVar(value="选择显示器 / 窗口，或直接拖拽框选区域")

        ttk.Label(self.dyn_card, text="抓屏模式", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", pady=3, padx=(4, 8))
        mode_cb = ttk.Combobox(self.dyn_card, textvariable=self.dyn_vars["screen_mode"],
                               values=("desktop", "window", "region"),
                               state="readonly", width=30)
        mode_cb.grid(row=0, column=1, sticky="ew", pady=3)
        mode_cb.bind("<<ComboboxSelected>>", lambda e: self._on_screen_mode())

        ttk.Label(self.dyn_card, text="选择显示器", style="Card.TLabel").grid(
            row=1, column=0, sticky="w", pady=3, padx=(4, 8))
        self.scr_mon_var = tk.StringVar()
        self.scr_mon_cb = ttk.Combobox(self.dyn_card, textvariable=self.scr_mon_var,
                                       state="readonly", width=44)
        self.scr_mon_cb.grid(row=1, column=1, sticky="ew", pady=3)
        self.scr_mon_cb.bind("<<ComboboxSelected>>", lambda e: self._on_pick_monitor())
        ttk.Button(self.dyn_card, text="刷新", width=6,
                   command=self._refresh_monitors).grid(row=1, column=2, padx=(4, 2))

        ttk.Label(self.dyn_card, text="程序界面(窗口)", style="Card.TLabel").grid(
            row=2, column=0, sticky="w", pady=3, padx=(4, 8))
        self.scr_win_var = tk.StringVar()
        self.scr_win_cb = ttk.Combobox(self.dyn_card, textvariable=self.scr_win_var,
                                       state="readonly", width=44)
        self.scr_win_cb.grid(row=2, column=1, sticky="ew", pady=3)
        self.scr_win_cb.bind("<<ComboboxSelected>>", lambda e: self._on_pick_window())
        ttk.Button(self.dyn_card, text="刷新", width=6,
                   command=self._refresh_windows).grid(row=2, column=2, padx=(4, 2))

        ttk.Label(self.dyn_card, text="采集区域 x,y,w,h", style="Card.TLabel").grid(
            row=3, column=0, sticky="w", pady=3, padx=(4, 8))
        ttk.Entry(self.dyn_card, textvariable=self.dyn_vars["screen_region"], width=34).grid(
            row=3, column=1, sticky="ew", pady=3)
        ttk.Button(self.dyn_card, text="🖱 拖拽框选",
                   command=self._drag_region).grid(row=3, column=2, padx=(4, 2))

        ttk.Label(self.dyn_card, text="系统音频设备", style="Card.TLabel").grid(
            row=4, column=0, sticky="w", pady=3, padx=(4, 8))
        ttk.Entry(self.dyn_card, textvariable=self.dyn_vars["screen_audio"], width=34).grid(
            row=4, column=1, sticky="ew", pady=3)
        # 说明文字并入下方独占整行的提示区：绝不能占 column=2，否则列宽会把
        # column=1（所有输入框所在列）在固定宽度对话框里挤成 0 宽导致输入框不可见。
        # （与 _build_soundcard_shared 同类修复；screen 面板此前遗漏。）

        tk.Label(self.dyn_card, textvariable=self.scr_status_var, bg=th.BG_CARD,
                 fg=th.CYAN, font=th.MONO_SM, anchor="w").grid(
            row=5, column=0, columnspan=3, sticky="ew", pady=(6, 2), padx=4)
        ttk.Label(self.dyn_card, text=(
            "选显示器 = 抓整块屏（含副屏）；选程序窗口 = 只抓那个窗口；"
            "拖拽框选 = 自定义任意大小区域。三种方式都会自动切换到对应模式。\n"
            "系统音频：none=不要声音；填 dshow 设备名=采集系统/麦克风声音。"),
            style="MutedCard.TLabel").grid(row=6, column=0, columnspan=3, sticky="w", padx=4)
        self.dyn_card.columnconfigure(1, weight=1)

        self._monitors = []
        self._windows = []
        self._refresh_monitors(initial=region)
        self._refresh_windows(initial=title)
        # v10：抓屏也可叠加声卡（系统声音/USB 声卡）
        self._build_soundcard_shared(7)

    def _on_screen_mode(self):
        m = self.dyn_vars["screen_mode"].get()
        tips = {"desktop": "desktop：抓取主屏全屏（-i desktop）",
                "window": "window：抓取指定标题的窗口，请从上方选择程序界面",
                "region": "region：抓取指定像素区域，可拖拽框选或选整块显示器"}
        self.scr_status_var.set(tips.get(m, ""))

    def _refresh_monitors(self, initial=""):
        """枚举显示器回填下拉；失败给出中文降级提示，不阻断手填。"""
        try:
            self._monitors = SC.list_monitors()
        except Exception:
            self._monitors = []
        labels = [m["name"] for m in self._monitors]
        self.scr_mon_cb.configure(values=labels or ["（枚举失败，可手填区域）"])
        # 若当前区域恰好等于某块屏，回显为该屏，方便用户知道选了哪块
        for m in self._monitors:
            if SC.format_region(m) == initial:
                self.scr_mon_var.set(m["name"])
                return
        if labels:
            self.scr_mon_var.set("")  # 不擅自改用户手填的区域

    def _refresh_windows(self, initial=""):
        try:
            self._windows = SC.list_windows()
        except Exception:
            self._windows = []
        labels = [w["title"] for w in self._windows]
        self.scr_win_cb.configure(values=labels or ["（未枚举到窗口）"])
        if initial and initial in labels:
            self.scr_win_var.set(initial)
        else:
            self.scr_win_var.set("")

    def _on_pick_monitor(self):
        name = self.scr_mon_var.get()
        m = next((x for x in self._monitors if x["name"] == name), None)
        if not m:
            return
        self.dyn_vars["screen_region"].set(SC.format_region(m))
        self.dyn_vars["screen_mode"].set("region")
        self.scr_status_var.set("已选 %s → 区域 %s（mode=region）"
                                % (m["name"], SC.format_region(m)))

    def _on_pick_window(self):
        title = self.scr_win_var.get()
        w = next((x for x in self._windows if x["title"] == title), None)
        if not w:
            return
        self.dyn_vars["window_title"].set(w["title"])
        self.dyn_vars["screen_mode"].set("window")
        self.scr_status_var.set("已选窗口「%s」→ mode=window（标题精确匹配）" % w["title"])

    def _drag_region(self):
        """覆盖整个虚拟桌面的半透明遮罩，拖拽框选后写回 screen_region。

        多屏关键点：遮罩用 geometry 定位到虚拟桌面原点（可能为负坐标），
        Canvas 事件坐标是相对遮罩左上角的偏移，要加上虚拟桌面原点才是
        物理像素坐标——这正是 gdigrab -offset_x/-offset_y 需要的值。
        """
        vd = SC.virtual_desktop()
        vx, vy, vw, vh = vd["x"], vd["y"], vd["w"], vd["h"]
        sel = tk.Toplevel(self)
        sel.title("拖拽框选采集区域")
        sel.overrideredirect(True)          # 无边框，纯粹当遮罩
        sel.attributes("-alpha", 0.35)
        sel.attributes("-topmost", True)
        sel.configure(bg="#000000")
        sel.geometry("%dx%d+%d+%d" % (vw, vh, vx, vy))
        canvas = tk.Canvas(sel, width=vw, height=vh, bg="#000000", highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        canvas.create_text(vw // 2, 40,
                           text="按住左键拖拽框选采集区域，松开确定；Esc 取消",
                           fill="#ecfeff", font=th.UI_FONT_B)
        drag = {"x0": 0, "y0": 0, "rect": None}

        def press(e):
            drag["x0"], drag["y0"] = e.x, e.y
            if drag["rect"]:
                canvas.delete(drag["rect"])
            drag["rect"] = canvas.create_rectangle(
                e.x, e.y, e.x, e.y, outline=th.CYAN, width=2,
                fill="#0e7490", stipple="gray50")

        def motion(e):
            if drag["rect"]:
                canvas.coords(drag["rect"], drag["x0"], drag["y0"], e.x, e.y)

        def release(e):
            xs, ys = sorted((drag["x0"], e.x)), sorted((drag["y0"], e.y))
            # 加上虚拟桌面原点 -> 物理像素坐标；w/h 取绝对差，方向无关
            x, y = vx + xs[0], vy + ys[0]
            w, h = max(2, xs[1] - xs[0]), max(2, ys[1] - ys[0])
            region = SC.format_region((x, y, w, h))
            self.dyn_vars["screen_region"].set(region)
            self.dyn_vars["screen_mode"].set("region")
            self.scr_status_var.set("已框选区域 %s（mode=region，%d 屏虚拟桌面）"
                                    % (region, vd["monitor_count"]))
            sel.destroy()

        def cancel(_=None):
            self.scr_status_var.set("已取消框选，区域保持不变")
            sel.destroy()

        canvas.bind("<ButtonPress-1>", press)
        canvas.bind("<B1-Motion>", motion)
        canvas.bind("<ButtonRelease-1>", release)
        sel.bind("<Escape>", cancel)
        canvas.focus_set()

    # ---- 逻辑：收集 -> 调用后端
    def _save(self):
        try:
            t = _type_of(self.vars["type"].get())
            name = self.vars["name"].get().strip() or ("来源-" + t)
            top = {"name": name, "type": t,
                   "format": self.vars["format"].get().strip(),
                   "url": "", "device": "",
                   "enabled": bool(self.vars["enabled"].get()),
                   "tags": [x.strip() for x in self.vars["tags"].get().split(",") if x.strip()],
                   "cfg": {}}
            for sec, key, _label, default, is_int in SOURCE_FIELDS.get(t, []):
                if key not in self.dyn_vars:
                    continue
                raw = self.dyn_vars[key].get().strip()
                val = _as_int(raw, _as_int(default, 0)) if is_int else raw
                if sec == "top":
                    top[key] = val
                else:
                    top["cfg"][key] = val
            # v10：声卡字段由公共面板/专用面板写入 dyn_vars，统一收集到 cfg
            if "soundcard" in self.dyn_vars:
                sc_dev = self.dyn_vars["soundcard"].get().strip()
                if sc_dev and sc_dev != "（无）":
                    top["cfg"]["soundcard"] = sc_dev
                else:
                    top["cfg"]["soundcard"] = ""
            if "soundcard_mode" in self.dyn_vars:
                raw_mode = self.dyn_vars["soundcard_mode"].get()
                # 下拉存中文标签，反查 key；也是 key 则原样保留
                mode_key = raw_mode
                for k, lab in SOUNDCARD_MODES:
                    if raw_mode == lab:
                        mode_key = k
                        break
                top["cfg"]["soundcard_mode"] = mode_key
            if t == "camera":
                # 仅当用户改了 IP / 品牌 / 账号 / 高级参数时才重算 URL；
                # 否则沿用原地址，避免手填 URL 或只改名称/标签时被覆盖。
                cam_cfg = top["cfg"]
                ip = str(cam_cfg.get("ip", "") or "").strip()
                label = self.cam_brand_var.get()
                brand = (self._brand_keys[self._brand_labels.index(label)]
                         if label in self._brand_labels else "hikvision")
                cam_cfg["brand"] = brand
                orig = getattr(self, "_cam_orig", {})
                changed = (ip != str(orig.get("ip", "")) or
                           brand != orig.get("brand") or
                           bool(self.cam_url_var.get().strip()) and
                           self.cam_url_var.get().strip() != orig.get("url"))
                if brand == "custom":
                    url = self.cam_url_var.get().strip()
                    if not url:
                        raise RuntimeError("自定义 RTSP 请填写完整地址")
                elif changed and ip:
                    url = CP.build_url(
                        brand, ip,
                        user=str(cam_cfg.get("user", "") or ""),
                        pwd=str(cam_cfg.get("pwd", "") or ""),
                        port=cam_cfg.get("rtsp_port"),
                        channel=_as_int(cam_cfg.get("channel", 1), 1),
                        stream=cam_cfg.get("stream_type", "main"))
                else:
                    url = self.cam_url_var.get().strip() or str(orig.get("url", ""))
                if not url:
                    raise RuntimeError("请填写摄像头 IP 或完整 RTSP 地址")
                top["url"] = url
                cam_cfg["camera_url"] = url
            srv = self.app.srv
            if self.source:
                sid = self.source["id"]
                patch = dict(top)   # top 已含最新 cfg 片段，整体提交
                updated = srv.sources.update(sid, patch)
                if updated is None:
                    raise RuntimeError("来源不存在或更新失败")
                srv.mark_dirty()
                # 来源被编辑后，若正在被通道使用则重启使修改立即生效
                restarted = srv.restart_channels_of_source(sid)
                if restarted:
                    self.app.log("[UI] 来源已更新并重启通道: " + ", ".join(restarted))
                self.app._toast("来源已保存（%s）" % sid)
            else:
                sid, err = srv.add_source(top)
                if not sid:
                    raise RuntimeError(err or "新增来源失败")
                self.app._toast("已新增来源 %s" % sid)
            self.app._refresh_all()
            self.destroy()
        except Exception as e:
            messagebox.showerror("保存失败", str(e), parent=self)
            self.app.log("[UI] 保存来源异常: %s" % e)


# ---------------------------------------------------------------- 输出编辑弹窗
class OutputDialog(tk.Toplevel):
    """编辑通道输出：组播 / 单播 勾选 + 目标、网卡、TTL、编码参数。"""

    def __init__(self, app, key):
        super().__init__(app.root)
        self.app = app
        self.key = key
        self.ch = app.srv.channel_by_key(key)
        if self.ch is None:
            self.destroy()
            return
        self.title("编辑输出 · " + key)
        self.configure(bg=th.BG)
        self.resizable(False, False)
        self.transient(app.root)
        self.grab_set()
        self.geometry("560x600+240+100")
        cfg = self.ch.cfg

        outs = th.card(self, "输出协议（可多选，组播+单播可同时输出）")
        outs.pack(fill="x", padx=12, pady=(12, 6))
        self.out_vars = {}
        current = cfg.get("outputs", []) or []
        for i, (code, label) in enumerate(OUTPUT_LABELS):
            v = tk.BooleanVar(value=code in current)
            self.out_vars[code] = v
            ttk.Checkbutton(outs, text=label, variable=v).grid(
                row=i // 4, column=i % 4, sticky="w", padx=6, pady=4)

        addr = th.card(self, "组播 / 单播参数")
        addr.pack(fill="x", padx=12, pady=6)
        self.vars = {
            "group": tk.StringVar(value=str(cfg.get("group", "239.255.43.100"))),
            "port": tk.StringVar(value=str(cfg.get("port", 6001))),
            "unicast": tk.StringVar(value=str(cfg.get("unicast", "127.0.0.1:6002"))),
            "iface": tk.StringVar(value=str(cfg.get("iface", ""))),
            "ttl": tk.StringVar(value=str(cfg.get("ttl", 1))),
        }
        rows = [("组播组", "group"), ("组播端口", "port"),
                ("单播目标 ip:port", "unicast"), ("输出网卡 IP", "iface"), ("TTL", "ttl")]
        for r, (label, k) in enumerate(rows):
            ttk.Label(addr, text=label, style="Card.TLabel").grid(row=r, column=0, sticky="w", pady=3)
            ttk.Entry(addr, textvariable=self.vars[k], width=32).grid(row=r, column=1, sticky="ew", pady=3)
        addr.columnconfigure(1, weight=1)

        enc = th.card(self, "编码参数")
        enc.pack(fill="x", padx=12, pady=6)
        for k, label, cfgkey, default in (
            ("width", "宽度", "width", 1280), ("height", "高度", "height", 720),
            ("fps", "帧率", "fps", 25), ("vbitrate", "码率 kbps", "vbitrate", 2000),
        ):
            self.vars[k] = tk.StringVar(value=str(cfg.get(cfgkey, default)))
        for r, (cols) in enumerate([(("width", "宽度"), ("height", "高度")),
                                    (("fps", "帧率"), ("vbitrate", "码率 kbps"))]):
            for c, (k, label) in enumerate(cols):
                ttk.Label(enc, text=label, style="Card.TLabel").grid(row=r, column=c * 2, sticky="w", pady=3, padx=4)
                ttk.Entry(enc, textvariable=self.vars[k], width=16).grid(row=r, column=c * 2 + 1, sticky="ew", pady=3)
        # v12 画质档位：speed=多流极端省CPU；balanced=默认清晰且可控；quality=最佳画质
        self.vars["quality"] = tk.StringVar(value=str(cfg.get("quality", "balanced") or "balanced"))
        self.vars["enc_threads"] = tk.StringVar(value=str(cfg.get("enc_threads", 2) or 2))
        ttk.Label(enc, text="画质档位", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=3, padx=4)
        ttk.Combobox(enc, textvariable=self.vars["quality"], width=14, state="readonly",
                     values=("balanced", "quality", "speed")).grid(row=2, column=1, sticky="ew", pady=3)
        ttk.Label(enc, text="编码线程", style="Card.TLabel").grid(row=2, column=2, sticky="w", pady=3, padx=4)
        ttk.Entry(enc, textvariable=self.vars["enc_threads"], width=16).grid(row=2, column=3, sticky="ew", pady=3)
        ttk.Label(enc, text="画质：balanced 默认清晰省CPU；quality 最清晰(少流)；speed 多流压力时省CPU",
                  style="Muted.TLabel").grid(row=3, column=0, columnspan=4, sticky="w", pady=(2, 6), padx=4)
        ttk.Label(self, text="提示：应用时若通道正在运行会自动重启（中断约 1 秒）。",
                  style="Muted.TLabel").pack(anchor="w", padx=14)

        btns = tk.Frame(self, bg=th.BG)
        btns.pack(fill="x", padx=12, pady=12)
        ttk.Button(btns, text="应用", style="Accent.TButton",
                   command=self._apply).pack(side="right", padx=(8, 0))
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right")

    def _apply(self):
        try:
            patch = {
                "outputs": [code for code, _ in OUTPUT_LABELS if self.out_vars[code].get()],
                "group": self.vars["group"].get().strip() or "239.255.43.100",
                "port": _as_int(self.vars["port"].get(), 6001),
                "unicast": self.vars["unicast"].get().strip() or "127.0.0.1:6002",
                "iface": self.vars["iface"].get().strip(),
                "ttl": _as_int(self.vars["ttl"].get(), 1),
                "width": _as_int(self.vars["width"].get(), 1280),
                "height": _as_int(self.vars["height"].get(), 720),
                "fps": _as_int(self.vars["fps"].get(), 25),
                "vbitrate": _as_int(self.vars["vbitrate"].get(), 2000),
                "quality": self.vars["quality"].get().strip() or "balanced",
                "enc_threads": max(1, min(8, _as_int(self.vars["enc_threads"].get(), 2))),
            }
            if not patch["outputs"]:
                raise RuntimeError("请至少勾选一个输出协议")
            was_running = self.ch.is_running()
            self.ch.set_cfg(patch, apply_now=True)
            self.app.srv.mark_dirty()
            self.app._toast("输出已应用到 %s%s" % (self.key, "（已重启）" if was_running else ""))
            self.app._refresh_all()
            self.destroy()
        except Exception as e:
            messagebox.showerror("应用失败", str(e), parent=self)
            self.app.log("[UI] 应用输出异常: %s" % e)


# ---------------------------------------------------------------- 场景向导弹窗
class SceneDialog(tk.Toplevel):
    """场景向导：列出内置+自定义场景，选中后点「套用」返回场景字典。"""

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("场景向导 · 一键套用")
        self.configure(bg=th.BG)
        self.transient(app.root)
        self.grab_set()
        self.geometry("720x520+220+140")
        self.result = None

        tk.Label(self, text="选一个场景，快速套用到选中通道（或据此新建通道）",
                 bg=th.BG, fg=th.CYAN, font=th.UI_FONT_B).pack(anchor="w", padx=14, pady=(12, 6))

        card = th.card(self, "场景列表")
        card.pack(fill="both", expand=True, padx=12, pady=4)
        self.scenes = PF.all_scenes()
        self.tree, box = _make_tree(
            card, ("cat", "name", "tip"),
            ("分类", "场景名称", "说明 / 提示"), (110, 300, 320), height=14)
        box.pack(fill="both", expand=True, padx=6, pady=6)
        for s in self.scenes:
            self.tree.insert("", "end", values=(
                s.get("category", ""), s.get("name", s.get("id", "")),
                s.get("desc") or s.get("tips") or ""))
        self.tree.bind("<Double-1>", lambda e: self._ok())

        bar = tk.Frame(self, bg=th.BG)
        bar.pack(fill="x", padx=12, pady=(6, 12))
        ttk.Button(bar, text="套用", style="Accent.TButton", command=self._ok).pack(side="right", padx=6)
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="right")

    def _ok(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showwarning("场景向导", "请先选中一个场景", parent=self)
            return
        self.result = self.scenes[self.tree.index(sel[0])]
        self.destroy()


# ---------------------------------------------------------------- 专门播放器
class PlayerWindow(tk.Toplevel):
    """通道专门播放器。

    能力边界写清楚，不把抓帧说成播放：
      1) 内置预览：与矩阵监视同源抓 PNG，约 1 帧/秒，用来确认「有没有画面」；
      2) 全帧率播放：一键调用本机 ffplay / VLC 拉 HTTP-TS，无需浏览器插件。
    后台线程只负责取 PNG；Tk 控件只在主线程 after() 回调里被触碰。
    """
    GRAB_MS = 900                       # 抓帧间隔，另有单飞保护

    def __init__(self, app, key):
        super().__init__(app.root)
        self.app = app
        self.key = key
        self._stop = threading.Event()
        self._frames = queue.Queue(maxsize=2)   # 只留最新帧，队列不无限增长
        self._busy = False
        self._photo = None              # 保持引用，避免 PhotoImage 被 GC 后画面空白
        self.title("AI-VOX3 专门播放器 · " + key)
        self.geometry("1000x700")
        self.minsize(760, 540)
        self.configure(bg=th.BG)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self._sync_url()
        self.after(100, self._pump)
        self.after(100, self._tick)
        self._state("正在取第一帧…")

    def _build(self):
        top = tk.Frame(self, bg=th.BG_CARD)
        top.pack(fill="x", padx=10, pady=8)
        ttk.Label(top, text="通道", style="Card.TLabel").pack(side="left", padx=(6, 4))
        self.key_var = tk.StringVar(value=self.key)
        keys = sorted(self.app.addr_map.keys()) or [self.key]
        self.key_box = ttk.Combobox(top, textvariable=self.key_var,
                                    state="readonly", width=22, values=keys)
        self.key_box.pack(side="left")
        self.key_box.bind("<<ComboboxSelected>>", lambda _e: self._switch())
        self.play_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="连续取帧", variable=self.play_var,
                        command=self._toggle).pack(side="left", padx=12)
        ttk.Button(top, text="刷新一帧",
                   command=self._request).pack(side="left", padx=3)
        ttk.Button(top, text="▶ 用 ffplay / VLC 播放", style="Accent.TButton",
                   command=self._external).pack(side="left", padx=10)

        stage = tk.Frame(self, bg="#050a14", highlightbackground=th.BORDER,
                         highlightthickness=1)
        stage.pack(fill="both", expand=True, padx=10, pady=4)
        self.screen = tk.Label(stage, text="正在取帧…", bg="#050a14",
                               fg=th.CYAN, font=th.MONO)
        self.screen.pack(fill="both", expand=True)

        bottom = tk.Frame(self, bg=th.BG_CARD)
        bottom.pack(fill="x", padx=10, pady=4)
        ttk.Label(bottom, text="HTTP-TS", style="Card.TLabel").pack(side="left", padx=(6, 4))
        self.url_var = tk.StringVar(value="")
        ttk.Entry(bottom, textvariable=self.url_var,
                  state="readonly").pack(side="left", fill="x", expand=True, pady=6)
        ttk.Button(bottom, text="复制地址",
                   command=self._copy_url).pack(side="left", padx=6)
        self.status_var = tk.StringVar(value="—")
        tk.Label(self, textvariable=self.status_var, bg=th.BG, fg=th.CYAN,
                 font=th.MONO_SM, anchor="w").pack(fill="x", padx=12)
        tk.Label(self, text=("内置预览为抓帧式（约 1 帧/秒，仅用于确认画面）；"
                            "全帧率、带声音的播放请点「用 ffplay / VLC 播放」打开 HTTP-TS。"),
                 bg=th.BG, fg=th.FG_MUTED, font=th.MONO_SM,
                 anchor="w").pack(fill="x", padx=12, pady=(0, 8))

    # ---- 状态 / 地址 ------------------------------------------------
    def _state(self, msg):
        try:
            self.status_var.set(str(msg)[:180])
        except Exception:
            pass

    def _sync_url(self):
        try:
            u = dict(self.app.addr_map.get(self.key_var.get(), {}))
            self.url_var.set(u.get("http-ts", ""))
        except Exception:
            self.url_var.set("")

    def _alive(self):
        """窗口销毁后 winfo_exists() 会抛 TclError，统一在这里吞掉。"""
        try:
            return not self._stop.is_set() and bool(self.winfo_exists())
        except Exception:
            return False

    def _after(self, ms, fn):
        try:
            if self._alive():
                self.after(ms, fn)
        except Exception:
            pass

    # ---- 抓帧 --------------------------------------------------------
    def _tick(self):
        if not self._alive():
            return
        if self.play_var.get():
            self._request()
        self._after(self.GRAB_MS, self._tick)

    def _request(self):
        """单飞抓帧：上一帧没回来就跳过本轮，避免后台线程无限堆积。"""
        if not self._alive() or self._busy:
            return
        self._busy = True
        key = self.key_var.get()
        app = self.app

        def work():
            try:
                png = app._snapshot_png(key, 960, 540)
                err = ""
            except Exception as e:
                png, err = None, str(e)
            try:
                while self._frames.qsize() >= 2:
                    self._frames.get_nowait()      # 只保留最新帧
                self._frames.put_nowait((key, png, err))
            except Exception:
                pass
            finally:
                self._busy = False

        threading.Thread(target=work, daemon=True).start()

    def _pump(self):
        if not self._alive():
            return
        try:
            while True:
                key, png, err = self._frames.get_nowait()
                if key != self.key_var.get():
                    continue                        # 切换通道前的迟到帧丢弃
                if png:
                    try:
                        self._photo = tk.PhotoImage(
                            data=base64.b64encode(png).decode("ascii"))
                        self.screen.configure(image=self._photo, text="")
                        self._state("画面正常 · HTTP-TS 抓帧 · %s"
                                    % time.strftime("%H:%M:%S"))
                    except Exception as e:
                        self._state("PNG 解码失败: %s" % e)
                else:
                    self._state("无画面: %s" % (err or "未知原因"))
        except queue.Empty:
            pass
        self._after(120, self._pump)

    # ---- 操作 --------------------------------------------------------
    def _switch(self):
        self.key = self.key_var.get()
        self.title("AI-VOX3 专门播放器 · " + self.key)
        self._sync_url()
        try:
            while True:
                self._frames.get_nowait()
        except queue.Empty:
            pass
        self._state("已切换通道，正在取帧…")
        self._request()

    def _toggle(self):
        if self.play_var.get():
            self._request()
        else:
            self._state("已暂停连续取帧")

    def _copy_url(self):
        u = self.url_var.get()
        if not u:
            self._state("暂无 HTTP-TS 地址，请先启动通道与 HTTP 服务")
            return
        self.clipboard_clear()
        self.clipboard_append(u)
        self._state("已复制 HTTP-TS 地址，可粘贴到 VLC / ffplay / 任意播放器")

    def _external(self):
        try:
            self.app._launch_external(self.key_var.get())
            self._state("已调用本机播放器拉 HTTP-TS")
        except Exception as e:
            self._state("外部播放器: %s" % e)

    def close(self):
        self._stop.set()
        try:
            if getattr(self.app, "_player", None) is self:
                self.app._player = None
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass


# ---------------------------------------------------------------- 主应用
class App:
    """所有状态与逻辑集中于此；UI 仅负责渲染后端数据。"""

    def __init__(self, root):
        self.root = root
        self.log_queue = []           # 后端日志 -> UI 线程的安全队列
        self.monitor_queue = queue.Queue()  # 监视帧 -> UI 线程的安全队列
        self.ui_queue = queue.Queue()       # 后台任务 -> 主线程回调（Tk 只在这里碰）
        self.addr_map = {}            # iid -> urls dict（地址页复制用）
        self.current_page = None
        self._monitors = {}           # (src_id, channel_key) -> {"stop": Event, "thread": Thread}
        self._player = None           # 专门播放器窗口（单例，避免重复开窗）
        # v12：矩阵多格抓帧并发闸门。每格每轮都 subprocess 起 ffmpeg 解码，
        # 不设限会 N 路同时抢 CPU，与编码进程互相拖累造成全局卡顿。
        self._snap_gate = threading.Semaphore(Z.SNAP_MAX_PARALLEL)

        # 后端引擎：直接复用，不重写
        self.srv = Z.MediaServer(http_port=8090, on_log=self._on_log)
        self.http_port_var = tk.StringVar(value=str(self.srv.http_port))

        self.header, content = th.setup(
            root, "AI-VOX3 流媒体服务器 v10.3",
            "统计在上 · 功能在下 · 多来源进 / 多通道组播+单播同步出",
            size="1200x780", minsize=(1000, 640))
        content.columnconfigure(0, weight=1)
        content.rowconfigure(2, weight=1)

        self._build_control_bar(content).grid(row=0, column=0, sticky="ew", pady=(0, 10))
        self._build_stats(content).grid(row=1, column=0, sticky="ew", pady=(0, 10))
        self._build_main(content).grid(row=2, column=0, sticky="nsew")

        # 恢复上次保存的配置（失败不阻断启动）
        try:
            self.srv.load_state()
            self.http_port_var.set(str(self.srv.http_port))
        except Exception as e:
            self.log("[配置] 恢复失败: %s" % e)

        root.protocol("WM_DELETE_WINDOW", self._on_close)
        # Ctrl+Q 快捷退出（与浏览器/编辑器习惯一致），任何页面都可用
        try:
            root.bind_all("<Control-q>", lambda e: self._quit_app())
            root.bind_all("<Control-Q>", lambda e: self._quit_app())
        except Exception:
            pass

        # 启动即拉起 HTTP 服务：WEB 管理页 / HTTP-TS 拉流 / getSnapshot 快照全都依赖它。
        # 端口被占用时不弹错误框、不阻断界面，只写日志，用户可在控制栏改端口后手动启动。
        try:
            if self.srv.start_http():
                self.server_state.configure(text="● 服务器运行中", fg=th.GREEN)
                self.log("[UI] HTTP 服务已自动启动 :%d（WEB / HTTP-TS / 预览均可用）"
                         % self.srv.http_port)
            else:
                self.log("[UI] HTTP 端口 %d 启动失败（可能被占用），请在控制栏改端口后点「启动服务器」"
                         % self.srv.http_port)
        except Exception as e:
            self.log("[UI] HTTP 自动启动异常: %s" % e)

        # 依赖自检：ffmpeg 缺失时通道一定起不来，直接在启动时讲清楚，
        # 避免用户点「全部启动」看到一堆 "[启动失败]" 却不知道缺什么。
        try:
            if not Z.find_ffmpeg():
                self.log("[依赖] 未找到 ffmpeg.exe！通道无法出流。"
                         "请把 ffmpeg.exe 放到本程序目录，或重新运行安装包。")
                self.root.after(700, lambda: messagebox.showwarning(
                    "缺少 ffmpeg",
                    "未找到 ffmpeg.exe，所有通道都无法出流。\n\n"
                    "解决办法（任选其一）：\n"
                    "1) 重新运行安装包（已内嵌 ffmpeg，装完即可用）；\n"
                    "2) 把 ffmpeg.exe 放到本程序所在目录；\n"
                    "3) 运行「安装ffmpeg到本目录.bat」自动下载（需联网）。",
                    parent=self.root))
        except Exception:
            pass
        # v10.3：ffplay 只影响「本地全帧率预览」，缺了不影响出流，
        # 所以只写日志不弹框，避免用户被二次打扰。
        try:
            if Z.find_ffmpeg() and not _find_ffplay():
                self.log("[依赖] 未找到 ffplay.exe：通道能正常出流，但「用 ffplay/VLC 播放」"
                         "将无法启动。重新运行安装包即可补齐（已内嵌 ffplay）。")
        except Exception:
            pass
        self._show_page("dashboard")
        self._refresh_all()
        self._drain_log()
        self.root.after(120, self._drain_monitor_queue)
        self.root.after(120, self._drain_ui_queue)
        self._schedule()
        self.log("[UI] 控制台已启动，HTTP 端口 " + self.http_port_var.get())
        self.log("[UI] 退出程序：点右上角「✕ 退出程序」或按 Ctrl+Q（会先停止所有通道）")

    # ================================================================ UI 构建
    def _build_control_bar(self, parent):
        bar = tk.Frame(parent, bg=th.BG_CARD, highlightbackground=th.BORDER,
                       highlightthickness=1)
        ttk.Label(bar, text="HTTP 端口", style="Card.TLabel").pack(side="left", padx=(12, 4))
        ttk.Entry(bar, textvariable=self.http_port_var, width=8).pack(side="left")
        self.server_state = tk.Label(bar, text="● 未启动", fg=th.FG_MUTED,
                                     bg=th.BG_CARD, font=th.UI_FONT_B)
        self.server_state.pack(side="left", padx=14)
        for text, cmd, style in (
            ("启动服务器", self._start_server, "Accent.TButton"),
            ("停止服务器", self._stop_server, "TButton"),
            ("全部启动", self._start_all, "TButton"),
            ("全部停止", self._stop_all, "TButton"),
            ("保存配置", self._save, "TButton"),
            ("打开WEB", self._open_web, "TButton"),
        ):
            ttk.Button(bar, text=text, style=style,
                       command=lambda c=cmd: self._safe(c)).pack(side="left", padx=3, pady=6)
        # 退出入口：原版本只能靠任务栏右键关窗口，最小化后尤其难找。
        # 固定在右端，任何窗口宽度都可见。
        ttk.Button(bar, text="✕ 退出程序", style="Danger.TButton",
                   command=lambda: self._safe(self._quit_app)).pack(
            side="right", padx=(3, 12), pady=6)
        return bar

    def _build_stats(self, parent):
        row = tk.Frame(parent, bg=th.BG)
        self.cards = {
            "channels": StatCard(row, "通道总数", th.CYAN),
            "running": StatCard(row, "运行中", th.GREEN),
            "sources": StatCard(row, "来源总数", th.BLUE),
            "online": StatCard(row, "在线来源", th.GREEN),
            "bandwidth": StatCard(row, "总带宽 Mbps", th.AMBER),
            "readers": StatCard(row, "观众数", th.CYAN),
            "mcast": StatCard(row, "组播通道", th.BLUE),
            "ucast": StatCard(row, "单播通道", th.BLUE),
        }
        return row

    def _build_main(self, parent):
        main = tk.Frame(parent, bg=th.BG)
        main.columnconfigure(1, weight=1)
        main.rowconfigure(0, weight=1)

        nav = tk.Frame(main, bg=th.BG_CARD, width=170)
        nav.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        nav.pack_propagate(False)
        tk.Label(nav, text="功能分区", bg=th.BG_CARD, fg=th.CYAN,
                 font=th.UI_FONT_B).pack(anchor="w", padx=12, pady=(14, 10))
        self.nav_buttons = {}
        for name, text in PAGES:
            b = tk.Button(nav, text=text, bg=th.BG_ELEV, fg=th.FG,
                          activebackground=th.BORDER, activeforeground=th.FG,
                          relief="flat", font=th.UI_FONT, anchor="w", padx=14, pady=9,
                          command=lambda n=name: self._show_page(n))
            b.pack(fill="x", padx=8, pady=3)
            self.nav_buttons[name] = b

        holder = tk.Frame(main, bg=th.BG)
        holder.grid(row=0, column=1, sticky="nsew")
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        self.pages = {}
        self.pages["sources"] = self._page_sources(holder)
        self.pages["channels"] = self._page_channels(holder)
        self.pages["matrix"] = self._page_matrix(holder)
        self.pages["dashboard"] = self._page_dashboard(holder)
        self.pages["web"] = self._page_web(holder)
        self.pages["addresses"] = self._page_addresses(holder)
        self.pages["system"] = self._page_system(holder)
        return main

    def _page_sources(self, holder):
        p = tk.Frame(holder, bg=th.BG)
        card = th.card(p, "输入源池（7 类来源，可被多个通道复用）")
        card.pack(fill="both", expand=True)
        cols = ("id", "name", "type", "format", "health", "refs")
        heads = ("ID", "名称", "类型", "格式", "健康", "引用通道")
        self.src_tree, box = _make_tree(card, cols, heads,
                                        (90, 170, 110, 90, 70, 260), height=14)
        box.pack(fill="both", expand=True, padx=6, pady=6)
        self.src_tree.bind("<Double-1>", lambda e: self._edit_source())
        bar = tk.Frame(card, bg=th.BG_CARD)
        bar.pack(fill="x", padx=6, pady=(0, 8))
        for text, cmd, style in (
            ("新增来源", self._new_source, "Accent.TButton"),
            ("编辑", self._edit_source, "TButton"),
            ("删除", self._del_source, "Danger.TButton"),
            ("探测", self._probe_one, "TButton"),
            ("探测全部", self._probe_all, "TButton"),
            ("用此来源新建通道", self._channel_from_source, "TButton"),
        ):
            ttk.Button(bar, text=text, style=style,
                       command=lambda c=cmd: self._safe(c)).pack(side="left", padx=3)
        # 探测加载态标签（probe 最长约 5s，给用户可见反馈）
        self.src_status = tk.Label(bar, text="", fg=th.AMBER, bg=th.BG_CARD,
                                   font=th.UI_FONT)
        self.src_status.pack(side="left", padx=8)
        return p

    def _page_matrix(self, holder):
        """转发矩阵：来源 × 通道 绑定网格；左键绑定，右键开/关实时画面监视。"""
        p = tk.Frame(holder, bg=th.BG)
        card = th.card(p, "转发矩阵 / 预览监视（左键：未绑定 → 主源 → 备源 → 解绑；右键：打开/关闭监视）")
        card.pack(fill="both", expand=True)
        bar = tk.Frame(card, bg=th.BG_CARD)
        bar.pack(fill="x", padx=6, pady=(6, 2))
        ttk.Label(bar, text="● 主源   ◐ 备源   ○ 未绑定   ▣ 监视中", style="MutedCard.TLabel").pack(
            side="left", padx=4)
        ttk.Button(bar, text="刷新矩阵", command=lambda: self._safe(self._refresh_matrix)).pack(side="right", padx=3)
        # 复用项目现成矩阵组件；右键回调开启/关闭格内预览
        self.matrix_view = MV.MatrixView(
            card, on_cell_click=self._on_matrix_cell,
            on_cell_right_click=self._on_matrix_monitor, theme=th)
        self.matrix_view.pack(fill="both", expand=True, padx=6, pady=6)
        bar2 = tk.Frame(card, bg=th.BG_CARD)
        bar2.pack(fill="x", padx=6, pady=(0, 6))
        self.matrix_status = tk.Label(bar2, text="", fg=th.CYAN, bg=th.BG_CARD,
                                      font=th.UI_FONT)
        self.matrix_status.pack(side="left", padx=4)
        ttk.Button(bar2, text="主备切换（活动通道）",
                   command=lambda: self._safe(self._failover_channel)).pack(side="right", padx=3)
        return p

    def _page_dashboard(self, holder):
        """统计大屏：复用 DashboardView（环形图/仪表/趋势/流表）。"""
        p = tk.Frame(holder, bg=th.BG)
        self.dashboard_view = DV.DashboardView(p, self.srv)
        self.dashboard_view.widget().pack(fill="both", expand=True)
        return p

    def _page_web(self, holder):
        """WEB 管理：服务器状态、WEB 面板入口、REST API 列表、局域网地址。"""
        p = tk.Frame(holder, bg=th.BG)

        top = th.card(p, "WEB 管理服务")
        top.pack(fill="x")
        ttk.Button(top, text="▶ 启动服务器", style="Accent.TButton",
                   command=lambda: self._safe(self._start_server)).grid(row=0, column=0, padx=6, pady=8)
        ttk.Button(top, text="■ 停止服务器", style="Danger.TButton",
                   command=lambda: self._safe(self._stop_server)).grid(row=0, column=1, padx=6)
        self.web_state = tk.Label(top, text="未知", fg=th.FG_MUTED, bg=th.BG_CARD,
                                  font=th.UI_FONT_B)
        self.web_state.grid(row=0, column=2, padx=14)
        ttk.Button(top, text="打开 WEB 管理面板",
                   command=lambda: self._safe(self._open_web)).grid(row=0, column=3, padx=6)
        ttk.Label(top, text="面板地址", style="MutedCard.TLabel").grid(row=1, column=0, sticky="w", padx=6)
        self.web_url = tk.StringVar(value="")
        tk.Entry(top, textvariable=self.web_url, width=52, state="readonly",
                 bg=th.BG_ELEV, fg=th.CYAN, relief="flat").grid(
            row=1, column=1, columnspan=3, sticky="w", padx=6, pady=4)

        addr = th.card(p, "局域网访问地址（手机 / 其它电脑可直接打开 WEB 面板）")
        addr.pack(fill="x", pady=(8, 0))
        self.web_lan = tk.StringVar(value="读取中…")
        tk.Label(addr, textvariable=self.web_lan, bg=th.BG_CARD, fg=th.FG,
                 font=th.MONO_SM, justify="left", anchor="w").pack(fill="x", padx=8, pady=6)

        apic = th.card(p, "REST API（/index/api/…  ·  点击一行复制完整地址）")
        apic.pack(fill="both", expand=True, pady=(8, 0))
        self.api_tree, abox = _make_tree(apic, ("api",), ("接口路径",), (720,), height=12)
        abox.pack(fill="both", expand=True, padx=6, pady=6)
        self.api_tree.bind("<Double-1>", lambda e: self._safe(self._copy_api))
        ttk.Button(apic, text="复制选中 API 地址", style="Accent.TButton",
                   command=lambda: self._safe(self._copy_api)).pack(pady=(0, 6))
        return p

    def _page_channels(self, holder):
        p = tk.Frame(holder, bg=th.BG)
        card = th.card(p, "通道与输出（组播 + 单播同步输出）")
        card.pack(fill="both", expand=True)
        cols = ("name", "key", "state", "active", "bw")
        heads = ("名称", "app/stream", "运行态", "活动来源", "带宽")
        self.ch_tree, box = _make_tree(card, cols, heads,
                                       (150, 140, 90, 120, 110), height=14)
        box.pack(fill="both", expand=True, padx=6, pady=6)
        self.ch_tree.bind("<Double-1>", lambda e: self._edit_output())
        bar = tk.Frame(card, bg=th.BG_CARD)
        bar.pack(fill="x", padx=6, pady=(0, 8))
        for text, cmd, style in (
            ("新增通道", self._new_channel, "Accent.TButton"),
            ("删除", self._del_channel, "Danger.TButton"),
            ("启动", self._start_channel, "TButton"),
            ("停止", self._stop_channel, "TButton"),
            ("重启", self._restart_channel, "TButton"),
            ("编辑输出", self._edit_output, "TButton"),
            ("场景向导", self._apply_scene_wizard, "TButton"),
        ):
            ttk.Button(bar, text=text, style=style,
                       command=lambda c=cmd: self._safe(c)).pack(side="left", padx=3)
        return p

    def _page_addresses(self, holder):
        p = tk.Frame(holder, bg=th.BG)
        card = th.card(p, "拉流地址与专门播放器（HTTP-TS 恒可用）")
        card.pack(fill="both", expand=True)
        # 第一列就是推荐地址：只要通道在跑，HTTP-TS 一定能拉到 TS；
        # HTTP-FLV / HLS 只有启用对应 Sink 时才有数据，未启用时显示「—」。
        cols = ("ch", "ts", "mcast", "ucast", "flv", "hls")
        heads = ("通道 key", "HTTP-TS（推荐）", "组播地址", "单播地址", "HTTP-FLV", "HLS")
        self.addr_tree, box = _make_tree(card, cols, heads,
                                         (130, 290, 210, 190, 260, 260), height=14)
        box.pack(fill="both", expand=True, padx=6, pady=6)
        ttk.Label(card, text=("提示：三种 HTTP 地址都可拉（FLV/HLS 首次拉取会自动启动转封装，"
                              "约等 2-8 秒）；VLC / ffplay 及通用播放器推荐直接用 HTTP-TS，无需预热。"),
                  style="MutedCard.TLabel").pack(anchor="w", padx=8, pady=(0, 6))
        bar = tk.Frame(card, bg=th.BG_CARD)
        bar.pack(fill="x", padx=6, pady=(0, 8))
        ttk.Label(bar, text="复制字段", style="Card.TLabel").pack(side="left", padx=(4, 4))
        self.copy_field = tk.StringVar(value="HTTP-TS")
        ttk.Combobox(bar, textvariable=self.copy_field, state="readonly", width=14,
                     values=("HTTP-TS", "全部", "组播", "单播", "HTTP-FLV",
                             "HLS", "WS-FLV")).pack(side="left")
        ttk.Button(bar, text="复制选中地址",
                   command=lambda: self._safe(self._copy_address)).pack(side="left", padx=8)
        ttk.Button(bar, text="▶ 专门播放器", style="Accent.TButton",
                   command=lambda: self._safe(self._open_player)).pack(side="left", padx=8)
        ttk.Button(bar, text="外部播放器打开",
                   command=lambda: self._safe(self._open_external_player)).pack(side="left", padx=3)
        ttk.Button(bar, text="刷新",
                   command=lambda: self._safe(self._refresh_addresses)).pack(side="left", padx=3)
        return p

    def _page_system(self, holder):
        p = tk.Frame(holder, bg=th.BG)
        top = th.card(p, "系统设置")
        top.pack(fill="x")
        ttk.Label(top, text="HTTP 端口（与控制栏同步）", style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(top, textvariable=self.http_port_var, width=10).grid(row=0, column=1, sticky="w", pady=4)
        self.auto_save_var = tk.BooleanVar(value=bool(self.srv.store.get("auto_save", True)))
        ttk.Checkbutton(top, text="自动保存配置", variable=self.auto_save_var,
                        command=lambda: self._safe(self._toggle_autosave)).grid(
            row=0, column=2, sticky="w", padx=20)
        ttk.Label(top, text="配置保存在 profiles.ConfigStore（下次启动自动恢复）",
                  style="MutedCard.TLabel").grid(row=1, column=0, columnspan=3, sticky="w")
        # v10.2：资源观测。用户反馈「运行后一堆 ffmpeg 进程」，这里给出真实数字，
        # 便于确认是否处于正常水位（正常 = 每运行通道 1 个 + 按需转封装）。
        self.proc_info = tk.Label(top, text="", bg=th.BG_CARD, fg=th.CYAN,
                                  font=th.MONO_SM, justify="left")
        self.proc_info.grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))

        # v11：缓存管理（与 WEB 系统页完全同步；同进程直接调 self.srv.cache）
        cache_card = th.card(p, "缓存管理（HLS / 录制 / 日志 / 临时 / 拉流录制）")
        cache_card.pack(fill="x", pady=(10, 0))
        cbar = tk.Frame(cache_card, bg=th.BG_CARD)
        cbar.pack(fill="x", padx=6, pady=(6, 2))
        self.cache_total_var = tk.StringVar(value="--")
        tk.Label(cbar, textvariable=self.cache_total_var, bg=th.BG_CARD, fg=th.CYAN,
                 font=th.UI_FONT_B).pack(side="left", padx=4)
        for text, cmd, style in (
            ("刷新统计", self._cache_refresh, "TButton"),
            ("清理过期缓存", self._cache_clean, "TButton"),
            ("强制清空", self._cache_force_clean, "Danger.TButton"),
        ):
            ttk.Button(cbar, text=text, style=style,
                       command=lambda c=cmd: self._safe(c)).pack(side="right", padx=3)
        cols = ("name", "count", "size", "oldest")
        heads = ("缓存类别", "文件数", "占用", "最旧时间")
        self.cache_tree, cbox = _make_tree(cache_card, cols, heads,
                                           (150, 80, 110, 180), height=6)
        cbox.pack(fill="x", padx=6, pady=4)
        # 自动清理策略配置行
        prow = tk.Frame(cache_card, bg=th.BG_CARD)
        prow.pack(fill="x", padx=6, pady=(2, 6))
        self.cache_enabled_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(prow, text="启用自动清理", variable=self.cache_enabled_var).grid(row=0, column=0, padx=4)
        ttk.Label(prow, text="保留时长(分)").grid(row=0, column=1, padx=4)
        self.cache_keep_var = tk.StringVar(value="30")
        ttk.Entry(prow, textvariable=self.cache_keep_var, width=8).grid(row=0, column=2, padx=4)
        ttk.Label(prow, text="容量阈值(MB)").grid(row=0, column=3, padx=4)
        self.cache_max_var = tk.StringVar(value="512")
        ttk.Entry(prow, textvariable=self.cache_max_var, width=8).grid(row=0, column=4, padx=4)
        ttk.Label(prow, text="扫描间隔(秒)").grid(row=0, column=5, padx=4)
        self.cache_interval_var = tk.StringVar(value="300")
        ttk.Entry(prow, textvariable=self.cache_interval_var, width=8).grid(row=0, column=6, padx=4)
        ttk.Button(prow, text="保存策略", style="Accent.TButton",
                   command=lambda: self._safe(self._cache_save_cfg)).grid(row=0, column=7, padx=6)
        self.cache_meta_var = tk.StringVar(value="")
        tk.Label(prow, textvariable=self.cache_meta_var, bg=th.BG_CARD, fg=th.FG_MUTED,
                 font=th.MONO_SM).grid(row=1, column=0, columnspan=8, sticky="w", padx=4)

        log_card = th.card(p, "运行日志")
        log_card.pack(fill="both", expand=True, pady=(10, 0))
        self.log_text = tk.Text(log_card, height=20, font=th.MONO_SM, bd=0,
                                bg="#070b14", fg=th.CYAN, insertbackground=th.CYAN,
                                relief="flat", wrap="word")
        lsb = ttk.Scrollbar(log_card, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=lsb.set)
        self.log_text.pack(side="left", fill="both", expand=True, padx=(4, 0), pady=4)
        lsb.pack(side="right", fill="y", pady=4)
        return p

    # ================================================================ v11 缓存管理
    def _cache_refresh(self):
        """从同进程 CacheManager 读取统计，刷新树与策略输入。"""
        if not hasattr(self, "cache_tree"):
            return
        info = self.srv.cache.scan()
        cats = info.get("categories", {})
        labels = info.get("labels", {})
        for row in self.cache_tree.get_children():
            self.cache_tree.delete(row)
        for key, lab in labels.items():
            c = cats.get(key, {})
            cnt = c.get("count", 0)
            size = c.get("bytes", 0)
            size_s = ("%.1f MB" % (size / 1048576.0)) if size >= 1048576 else ("%.1f KB" % (size / 1024.0))
            import datetime
            oldest = c.get("oldest", 0)
            tstr = datetime.datetime.fromtimestamp(oldest).strftime("%m-%d %H:%M") if oldest else "-"
            self.cache_tree.insert("", "end", values=(lab, cnt, size_s, tstr))
        self.cache_total_var.set("%d 个文件 · %.1f MB" %
                                 (info.get("total_files", 0), info.get("total_bytes", 0) / 1048576.0))
        cfg = info.get("config", {})
        self.cache_enabled_var.set(bool(cfg.get("enabled", True)))
        self.cache_keep_var.set(str(cfg.get("keep_minutes", 30)))
        self.cache_max_var.set(str(cfg.get("max_mb", 512)))
        self.cache_interval_var.set(str(cfg.get("interval_sec", 300)))

    def _cache_clean(self, force=False):
        if force:
            if not messagebox.askyesno(
                    "强制清空缓存",
                    "强制清空会删除全部缓存文件（含正在使用的 HLS 分片），可能导致当前播放中断。确定继续？"):
                return
        r = self.srv.cache.clean(force=force)
        self.log("[缓存] 清理：删除 %d 个，释放 %.1f MB，跳过 %d 个" %
                 (r.get("deleted", 0), r.get("bytes", 0) / 1048576.0, r.get("skipped", 0)))
        self._cache_refresh()

    def _cache_force_clean(self):
        self._cache_clean(force=True)

    def _cache_save_cfg(self):
        patch = {
            "enabled": "1" if self.cache_enabled_var.get() else "0",
            "keep_minutes": self.cache_keep_var.get(),
            "max_mb": self.cache_max_var.get(),
            "interval_sec": self.cache_interval_var.get(),
        }
        ok, msg = self.srv.cache.configure(patch)
        self.cache_meta_var.set("策略已保存" if ok else ("保存失败: " + msg))
        self.log("[缓存] " + self.cache_meta_var.get())
        self._cache_refresh()

    # ================================================================ 导航/刷新
    def _show_page(self, name):
        for key, frame in self.pages.items():
            if key == name:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        for key, b in self.nav_buttons.items():
            if key == name:
                b.configure(bg="#0e7490", fg="#ecfeff")
            else:
                b.configure(bg=th.BG_ELEV, fg=th.FG)
        self.current_page = name
        if name == "system":
            self._safe(self._cache_refresh)

    def _reschedule(self, fn, delay_ms):
        """窗口销毁后停止 after 链，避免退出时抛 TclError 噪音。"""
        try:
            if self.root.winfo_exists():
                self.root.after(delay_ms, fn)
        except Exception:
            pass

    def _drain_ui_queue(self):
        """后台线程投递的主线程回调；Tk 对象只在这里被触碰。"""
        try:
            while True:
                fn = self.ui_queue.get_nowait()
                try:
                    fn()
                except Exception as e:
                    self.log("[UI] 后台回调异常: %s" % e)
        except queue.Empty:
            pass
        finally:
            self._reschedule(self._drain_ui_queue, 120)

    def _schedule(self):
        """定时刷新统计（1.5s），不阻塞用户操作。"""
        self._reschedule(self._tick, REFRESH_MS)

    def _tick(self):
        try:
            self._refresh_stats()
            # 活动页做增量刷新，避免非活动页也重绘
            if self.current_page == "sources":
                self._refresh_sources()
            elif self.current_page == "channels":
                self._refresh_channels()
            elif self.current_page == "matrix":
                self._refresh_matrix()
            elif self.current_page == "dashboard":
                self._refresh_dashboard()
            elif self.current_page == "web":
                self._refresh_web()
            elif self.current_page == "addresses":
                self._refresh_addresses()
        except Exception as e:
            self.log("[UI] 定时刷新异常: %s" % e)
        finally:
            self._schedule()

    def _refresh_all(self):
        self._refresh_stats()
        self._refresh_sources()
        self._refresh_channels()
        self._refresh_addresses()
        self._refresh_matrix()
        self._refresh_web()
        if self.current_page == "dashboard":
            self._refresh_dashboard()
        try:
            self.auto_save_var.set(bool(self.srv.store.get("auto_save", True)))
        except Exception:
            pass

    def _refresh_stats(self):
        try:
            d = self.srv.dashboard()
        except Exception as e:
            self.log("[统计] 读取失败: %s" % e)
            return
        protos = dict(d.get("protocols") or [])
        self.cards["channels"].set(d.get("streams_total", 0))
        self.cards["running"].set(d.get("streams_running", 0))
        self.cards["sources"].set(d.get("source_count", 0))
        self.cards["online"].set(d.get("source_online", 0))
        self.cards["bandwidth"].set(d.get("bytes_speed_mbps", 0))
        self.cards["readers"].set(d.get("readers", 0))
        self.cards["mcast"].set(protos.get("组播", 0))
        self.cards["ucast"].set(protos.get("单播", 0))
        alive = bool(d.get("streams_running"))
        try:
            th.set_lamp(self.header, th.GREEN if alive else th.FG_MUTED)
        except Exception:
            pass
        try:
            st = Z.snap_cache_stats()
            self.proc_info.configure(
                text="ffmpeg 进程 %d 个  ·  抓帧缓存 %d 条 / 进行中 %d  ·  运行通道 %d"
                     % (Z.ffmpeg_proc_count(), st["entries"], st["inflight"],
                        d.get("streams_running", 0)))
        except Exception:
            pass

    def _keep_selection(self, tree, id_col, rows):
        """重绘 Treeview 并保留原选中项。

        根因修复：iid 必须取 id_col 对应的值。原实现固定用 values[0]（通道页是
        name）作 iid，而 keep 取的是 key 列，name != key 导致每次 1.5s 刷新后
        选中项丢失 —— 表现为「输出通道无法稳定选择启动」。
        """
        cols = list(tree["columns"] or ())
        idx = cols.index(id_col) if id_col in cols else 0
        try:
            sel = tree.selection()
            keep = tree.set(sel[0], id_col) if sel else None
        except Exception:
            keep = None
        for item in tree.get_children():
            tree.delete(item)
        restore = None
        for values in rows:
            iid = str(values[idx]) if idx < len(values) else str(values[0])
            try:
                tree.insert("", "end", iid=iid, values=values)
            except Exception:
                # 极端情况下标识重复：加序号后缀，不打断整表刷新
                tree.insert("", "end", iid="%s#%d" % (iid, len(tree.get_children())),
                            values=values)
            if iid == keep:
                restore = iid
        if restore:
            tree.selection_set(restore)
            tree.see(restore)

    def _refresh_sources(self):
        rows = []
        try:
            for s in self.srv.sources.to_list():
                health = HEALTH_CN.get(s.get("health", "unknown"), "未知")
                refs = ", ".join(s.get("refs", []) or []) or "—"
                rows.append((s.get("id", ""), s.get("name", ""),
                             TYPE_LABELS.get(s.get("type"), s.get("type", "")),
                             s.get("format") or "—", health, refs))
        except Exception as e:
            self.log("[来源] 刷新失败: %s" % e)
        self._keep_selection(self.src_tree, "id", rows)
        for item in self.src_tree.get_children():
            hid = self.src_tree.set(item, "health")
            color = next((v for k, v in HEALTH_COLOR.items() if HEALTH_CN.get(k) == hid),
                         th.FG_MUTED)
            self.src_tree.item(item, tags=(hid,))
        for k, v in HEALTH_COLOR.items():
            self.src_tree.tag_configure(HEALTH_CN.get(k), foreground=v)

    def _refresh_channels(self):
        rows = []
        try:
            for ch in self.srv.channels:
                cfg = ch.cfg
                state = ("运行中" if ch.is_running() else
                         ("错误" if getattr(ch, "last_error", "") else "已停止"))
                active = cfg.get("active_source") or "—"
                bw = "%.2f Mbps" % (ch.stats().get("mbps", 0))
                rows.append((cfg.get("name") or _ch_key(cfg), _ch_key(cfg),
                             state, active, bw))
        except Exception as e:
            self.log("[通道] 刷新失败: %s" % e)
        self._keep_selection(self.ch_tree, "key", rows)

    def _refresh_addresses(self):
        rows = []
        self.addr_map = {}
        try:
            ip = self.srv.http_ip()
            for src in self.srv.registry.values():
                try:
                    u = dict(src.urls(ip))
                except Exception:
                    u = {}
                self.addr_map[src.key] = u
                rows.append((src.key, u.get("http-ts", "—"),
                             u.get("multicast", "—"), u.get("unicast", "—"),
                             u.get("http-flv", "—"), u.get("hls", "—")))
        except Exception as e:
            self.log("[地址] 刷新失败: %s" % e)
        self._keep_selection(self.addr_tree, "ch", rows)

    # ================================================================ 转发矩阵（新增）
    def _refresh_matrix(self):
        """把矩阵真相喂给 MatrixView 组件渲染。"""
        try:
            mv = getattr(self, "matrix_view", None)
            if mv is None:
                return
            mv.set_data(self.srv.matrix.matrix())
            # 来源/通道被删除后停掉失效格子的抓帧线程，避免后台线程永久空转
            try:
                live_cells = set()
                for s in mv.sources:
                    for c in mv.channels:
                        live_cells.add((str(s["id"]), str(c["key"])))
                for cell in list(self._monitors):
                    if cell in live_cells:
                        continue
                    rec = self._monitors.pop(cell, None)
                    if rec:
                        rec["stop"].set()
                    try:
                        mv.set_monitored(cell[0], cell[1], False)
                    except Exception:
                        pass
            except Exception:
                pass
            # 窗口尺寸变化后同步预览帧尺寸，抓帧线程只读取缓存值，不碰 Tk
            for cell, rec in list((self._monitors or {}).items()):
                try:
                    rec["size"] = mv.frame_size(*cell)
                except Exception:
                    pass
        except Exception as e:
            self.log("[矩阵] 刷新失败: %s" % e)

    def _on_matrix_cell(self, src_id, channel_key, current_role):
        """点格子循环切换：none→primary(主)→backup(备)→none(解绑)。"""
        try:
            if current_role == "primary":
                # 已是主源 -> 降为备源
                self.srv.matrix.bind(src_id, channel_key, "backup")
                msg = "已降为备源"
            elif current_role == "backup":
                # 已是备源 -> 解绑
                self.srv.matrix.unbind(src_id, channel_key)
                msg = "已解绑"
            else:
                # 未绑定 -> 设为主源
                self.srv.matrix.bind(src_id, channel_key, "primary")
                msg = "已设为主源"
            try:
                self.srv.mark_dirty()
            except Exception:
                pass
            self.matrix_status.config(text="%s ← %s · %s" % (channel_key, src_id, msg))
            self._refresh_matrix()
            self._refresh_channels()
        except Exception as e:
            raise RuntimeError("矩阵绑定失败: %s" % e)

    def _failover_channel(self):
        """对顶部选中的活动通道做主备切换。"""
        ch = self._selected_channel()
        key = _ch_key(ch.cfg)
        before = ch.cfg.get("active_source", "")
        ch.failover()
        after = ch.cfg.get("active_source", "")
        self.matrix_status.config(text="%s 主备切换: %s → %s" % (key, before or "—", after or "—"))
        self._refresh_matrix()
        self._refresh_channels()
        self._toast("主备切换完成: %s → %s" % (before or "—", after or "—"))

    # ================================================================ 矩阵预览监视（新增）
    def _on_matrix_monitor(self, src_id, channel_key, enabled):
        """矩阵单元格右键：打开/关闭该通道的实时画面监视。"""
        cell = (str(src_id), str(channel_key))
        mv = getattr(self, "matrix_view", None)
        if mv is None:
            return
        if enabled:
            if cell in self._monitors:
                return
            stop = threading.Event()
            try:
                size = mv.frame_size(src_id, channel_key)
            except Exception:
                size = (160, 90)
            self._monitors[cell] = {"stop": stop, "thread": None, "size": size}
            mv.set_monitored(src_id, channel_key, True)
            mv.set_monitor_msg(src_id, channel_key, "正在取帧…")
            t = threading.Thread(target=self._monitor_worker,
                                 args=(cell, stop), daemon=True)
            self._monitors[cell]["thread"] = t
            t.start()
            self.matrix_status.config(
                text="%s ← %s：监视已打开（右键可关闭）" % (channel_key, src_id))
            self.log("[监视] 打开 %s ← %s" % (channel_key, src_id))
        else:
            rec = self._monitors.pop(cell, None)
            if rec:
                rec["stop"].set()
            mv.set_monitored(src_id, channel_key, False)
            self.matrix_status.config(
                text="%s ← %s：监视已关闭" % (channel_key, src_id))
            self.log("[监视] 关闭 %s ← %s" % (channel_key, src_id))

    def _monitor_worker(self, cell, stop):
        """后台抓帧线程；只取字节，Tk 对象全部在主线程创建。

        v12 多流稳定：抓帧前过并发闸门（非阻塞，抢不到就跳过本轮），
        失败时指数退避，避免多路同时失败还高频起 ffmpeg 形成进程风暴。
        """
        src_id, key = cell
        fails = 0
        while not stop.is_set():
            png, err = None, ""
            got_gate = self._snap_gate.acquire(blocking=False)
            if not got_gate:
                # 其他格正在抓帧，本轮跳过；短暂等待后重试，不堆积进程
                stop.wait(0.6)
                continue
            try:
                rec = self._monitors.get(cell) or {}
                w, h = rec.get("size") or (160, 90)
                png = self._snapshot_png(key, w, h)
                fails = 0
            except Exception as e:
                err = str(e) or "抓帧失败"
                fails += 1
            finally:
                self._snap_gate.release()
            if stop.is_set():
                return
            try:
                self.monitor_queue.put((cell, stop, png, err))
            except Exception:
                return
            # 成功 1.5s；失败逐次退避到最长 6s，减少无效解码进程
            delay = 1.5 if fails == 0 else min(6.0, 1.5 * (2 ** min(fails, 2)))
            stop.wait(delay)

    def _drain_monitor_queue(self):
        """主线程消费监视帧；Tk 对象只在主线程创建。"""
        try:
            while True:
                item = self.monitor_queue.get_nowait()
                try:
                    cell, stop, png, err = item
                except Exception:
                    continue
                current = self._monitors.get(cell)
                if not current or current.get("stop") is not stop:
                    continue
                mv = getattr(self, "matrix_view", None)
                if mv is None or not mv.winfo_exists():
                    continue
                try:
                    if png:
                        photo = tk.PhotoImage(
                            data=base64.b64encode(png).decode("ascii"))
                        mv.set_frame(cell[0], cell[1], photo)
                    else:
                        mv.set_monitor_msg(cell[0], cell[1], (err or "无画面")[:16])
                except Exception as e:
                    mv.set_monitor_msg(cell[0], cell[1], ("画面异常: %s" % e)[:16])
        except queue.Empty:
            pass
        finally:
            self._reschedule(self._drain_monitor_queue, 120)

    def _snapshot_png(self, key, width, height):
        """从运行中通道取一帧缩放 PNG。

        v10.2：统一走服务端 snapshot_png（TTL 缓存 + 单飞）。原来桌面矩阵每格
        每个刷新周期都自己起一个 ffmpeg，WEB 端再起一批，多格预览时进程数爆炸。
        """
        if not self.srv.api:
            raise RuntimeError("请先启动HTTP服务器")
        return self.srv.snapshot_png(key, width or 320, height or 180)

    def _stop_all_monitors(self):
        for cell, rec in list((self._monitors or {}).items()):
            try:
                rec.get("stop").set()
            except Exception:
                pass
        self._monitors.clear()

    # ================================================================ 统计大屏（新增）
    def _refresh_dashboard(self):
        try:
            self.dashboard_view.refresh(self.srv.dashboard())
        except Exception as e:
            self.log("[大屏] 刷新失败: %s" % e)

    # ================================================================ WEB 管理（新增）
    def _refresh_web(self):
        """服务器状态 + WEB 面板地址 + 局域网地址 + REST API 列表。"""
        try:
            running = bool(self.srv.api)
            self.web_state.config(
                text="● 服务器运行中（HTTP :%d）" % self._server_port() if running else "○ 服务器未启动",
                fg=th.GREEN if running else th.FG_MUTED)
        except Exception:
            pass
        try:
            ip = self.srv.http_ip()
            base = "http://%s:%d" % (ip, self._server_port())
            self.web_url.set(base + "/index/")
            try:
                d = self.srv.dashboard().get("lan", {}) or {}
                peers = d.get("peer_count", 0)
                lan = "本机面板：%s/index/\n局域网发现：%s   同网接收端：%d 台   发现组播 %s:%s" % (
                    base, d.get("ip", ip), peers, d.get("group", "—"), d.get("port", "—"))
            except Exception:
                lan = "本机面板：%s/index/\n（局域网发现暂不可用）" % base
            self.web_lan.set(lan)
        except Exception as e:
            self.web_lan.set("地址读取失败: %s" % e)
        # API 列表只在首次或空表时填入，避免每 1.5s 重绘闪烁
        try:
            if not self.api_tree.get_children():
                apis = list(getattr(Z, "API_LIST", [])) or [
                    "/index/api/getApiList", "/index/api/getDashboard",
                    "/index/api/getMediaList", "/index/api/addChannel"]
                self._keep_selection(self.api_tree, "api", [(a,) for a in apis])
        except Exception as e:
            self.log("[WEB] API 列表刷新失败: %s" % e)

    def _copy_api(self):
        sel = self.api_tree.selection()
        if not sel:
            raise RuntimeError("请先选中一行 API")
        api = self.api_tree.item(sel[0], "values")[0]
        ip = self.srv.http_ip()
        full = "http://%s:%d%s" % (ip, self._server_port(), api)
        self.root.clipboard_clear()
        self.root.clipboard_append(full)
        self._toast("已复制: " + full)

    # ================================================================ 场景向导（新增）
    def _apply_scene_wizard(self):
        """把 profiles 场景快速套用到选中通道（或据此新建通道）。"""
        dlg = SceneDialog(self)
        self.root.wait_window(dlg)
        scene = dlg.result
        if not scene:
            return
        try:
            ch = self._selected_channel()
        except RuntimeError:
            ch = None
        if ch:
            key = _ch_key(ch.cfg)
            base = dict(ch.cfg)
            idx_n = int(base.get("index", 1) or 1)
            newcfg = PF.apply_scene(scene.get("id"), base, idx_n, scene=scene)
            ch.set_cfg(newcfg, apply_now=True)
            self._toast("已套用场景「%s」到 %s" % (scene.get("name", scene.get("id")), key))
        else:
            n = len(self.srv.channels) + 1
            while self.srv.channel_by_key("live/ch%d" % n):
                n += 1
            cfg = PF.apply_scene(scene.get("id"), self.srv.default_channel(index=n), n,
                                 scene=scene)
            ok, err = self.srv.add_channel(cfg, auto_start=False)
            if not ok:
                raise RuntimeError(err)
            self.srv.channel_by_key(_ch_key(cfg)).start()
            self._toast("已用场景「%s」新建并启动通道" % scene.get("name", scene.get("id")))
        self._refresh_all()

    # ================================================================ 日志（线程安全）
    def _on_log(self, text):
        """后端 log 回调可能来自任意线程：只入队，UI 线程定时取出。"""
        try:
            self.log_queue.append(str(text))
        except Exception:
            pass

    def log(self, text):
        self._on_log(text)

    def _drain_log(self):
        try:
            n = 0
            while self.log_queue and n < 300:
                line = self.log_queue.pop(0)
                try:
                    self.log_text.insert("end", line + "\n")
                except Exception:
                    pass
                n += 1
            if n:
                try:
                    count = int(self.log_text.index("end-1c").split(".")[0])
                    if count > LOG_KEEP:
                        self.log_text.delete("1.0", "%d.0" % (count - LOG_KEEP + 500))
                    self.log_text.see("end")
                except Exception:
                    pass
        finally:
            self._reschedule(self._drain_log, 300)

    def _toast(self, msg):
        self.log("[UI] " + msg)

    def _safe(self, fn, *args):
        """按钮操作统一保护：单按钮异常不拖垮界面。"""
        try:
            return fn(*args)
        except Exception as e:
            messagebox.showerror("操作失败", str(e))
            self.log("[UI] 操作异常: %s" % e)

    # ================================================================ 服务器控制
    def _server_port(self):
        return _as_int(self.http_port_var.get(), 8090)

    def _start_server(self):
        self.srv.http_port = self._server_port()
        if self.srv.start_http():
            self.server_state.configure(text="● 服务器运行中", fg=th.GREEN)
            self.log("[UI] HTTP 服务已启动 :%d" % self.srv.http_port)
        else:
            raise RuntimeError("HTTP 端口 %d 启动失败（可能被占用）" % self.srv.http_port)

    def _stop_server(self):
        self.srv.stop_http()
        self.server_state.configure(text="● 已停止", fg=th.FG_MUTED)
        self.log("[UI] HTTP 服务已停止")

    def _start_all(self):
        self.srv.start_all()
        self._toast("已启动全部启用通道")
        self._refresh_all()

    def _stop_all(self):
        self.srv.stop_all()
        self._toast("已停止全部通道")
        self._refresh_all()

    def _save(self):
        if self.srv.save_state():
            self._toast("配置已保存")
        else:
            raise RuntimeError("配置保存失败")

    def _open_web(self):
        webbrowser.open("http://127.0.0.1:%d/index/" % self._server_port())

    def _toggle_autosave(self):
        val = bool(self.auto_save_var.get())
        try:
            self.srv.store.update({"auto_save": val})
            self._toast("自动保存已" + ("开启" if val else "关闭"))
        except Exception as e:
            raise RuntimeError("设置自动保存失败: %s" % e)

    # ================================================================ 来源页操作
    def _selected_source(self):
        sel = self.src_tree.selection()
        if not sel:
            raise RuntimeError("请先选中一个来源")
        sid = self.src_tree.set(sel[0], "id")
        s = self.srv.sources.get(sid)
        if not s:
            raise RuntimeError("来源不存在: %s" % sid)
        return s

    def _new_source(self):
        SourceDialog(self, None)

    def _edit_source(self):
        SourceDialog(self, self._selected_source())

    def _del_source(self):
        s = self._selected_source()
        if not messagebox.askyesno("确认删除", "确定删除来源 %s (%s)？\n相关通道绑定也会一并清除。" %
                                   (s["id"], s["name"])):
            return
        self.srv.del_source(s["id"])
        self._toast("已删除来源 " + s["id"])
        self._refresh_all()

    def _probe_one(self):
        s = self._selected_source()
        sid = s["id"]
        self.src_status.configure(text="探测中…")   # 加载态（probe 最长约 5s）

        def worker():
            try:
                r = self.srv.sources.probe(sid)
                self.ui_queue.put(lambda: (
                    self.src_status.configure(text=""),
                    self.log("[探测] %s -> %s %s" %
                             (sid, HEALTH_CN.get(r.get("health"), r.get("health")),
                              r.get("error", ""))),
                    self._refresh_stats(), self._refresh_sources()))
            except Exception as e:
                self.ui_queue.put(lambda e=e: (
                    self.src_status.configure(text=""),
                    self.log("[探测] 异常: %s" % e)))

        threading.Thread(target=worker, daemon=True).start()

    def _probe_all(self):
        self.src_status.configure(text="探测全部中…")

        def worker():
            try:
                results = self.srv.sources.probe_all()
                online = sum(1 for r in results if r.get("health") == "online")
                self.ui_queue.put(lambda res=results, on=online: (
                    self.src_status.configure(text=""),
                    self.log("[探测] 全部完成：%d/%d 在线" % (on, len(res))),
                    self._refresh_stats(), self._refresh_sources()))
            except Exception as e:
                self.ui_queue.put(lambda e=e: (
                    self.src_status.configure(text=""),
                    self.log("[探测] 异常: %s" % e)))

        threading.Thread(target=worker, daemon=True).start()

    def _channel_from_source(self):
        """用选中来源一键新建通道：自动绑定矩阵、设为主源并启动。"""
        s = self._selected_source()
        srv = self.srv
        n = len(srv.channels) + 1
        while srv.channel_by_key("live/ch%d" % n):
            n += 1
        cfg = srv.default_channel(index=n)
        cfg["name"] = "通道 %d · %s" % (n, s["name"])
        cfg["source"] = s["type"] if s["type"] in (
            "test", "capture", "screen", "camera", "ndi", "url") else "url"
        # 把来源的顶层字段/cfg 同步进通道（即便不经矩阵也能出流）
        cfg.update(dict(s.get("cfg") or {}))
        if s.get("url"):
            if s["type"] == "camera":
                cfg["camera_url"] = s["url"]
            else:
                cfg["url"] = s["url"]
        if s.get("device"):
            cfg["vdevice"] = s["device"]
        if s["type"] == "ndi" and s.get("device"):
            cfg["ndi_device"] = s["device"]
        cfg["active_source"] = s["id"]
        cfg["sources"] = [s["id"]]
        # 严格按 UI_API_GUIDE 顺序：add_channel → bind → start。
        # bind 的 _sync_cfg 只在通道已存在时写回 active_source/sources；
        # 先 start 会退回默认 test 源，故此处 auto_start=False。
        ok, err = srv.add_channel(cfg, auto_start=False)
        if not ok:
            raise RuntimeError(err)
        key = _ch_key(cfg)
        try:
            srv.matrix.set_active(key, s["id"])   # 绑定并同步 active_source 到通道 cfg
        except Exception as e:
            self.log("[矩阵] 绑定失败（通道已创建）: %s" % e)
        ch = srv.channel_by_key(key)
        if ch:
            ch.start()
        self._toast("已从来源 %s 新建并启动通道 %s（组播+单播同步输出）" % (s["id"], key))
        self._refresh_all()
        self._show_page("channels")

    # ================================================================ 通道页操作
    def _selected_channel(self):
        sel = self.ch_tree.selection()
        if not sel:
            raise RuntimeError("请先选中一个通道")
        key = self.ch_tree.set(sel[0], "key")
        ch = self.srv.channel_by_key(key)
        if not ch:
            raise RuntimeError("通道不存在: %s" % key)
        return ch

    def _new_channel(self):
        srv = self.srv
        n = len(srv.channels) + 1
        while srv.channel_by_key("live/ch%d" % n):
            n += 1
        cfg = srv.default_channel(index=n)  # 默认已含 multicast+unicast 双输出
        ok, err = srv.add_channel(cfg, auto_start=False)
        if not ok:
            raise RuntimeError(err)
        self._toast("已新增通道 live/ch%d（默认组播+单播，未启动）" % n)
        self._refresh_all()

    def _del_channel(self):
        ch = self._selected_channel()
        key = _ch_key(ch.cfg)
        if not messagebox.askyesno("确认删除", "确定删除通道 %s？" % key):
            return
        self.srv.del_channel(key)
        self._toast("已删除通道 " + key)
        self._refresh_all()

    def _start_channel(self):
        ch = self._selected_channel()
        ch.start()
        self._toast("已启动 " + _ch_key(ch.cfg))
        self._refresh_all()

    def _stop_channel(self):
        ch = self._selected_channel()
        ch.stop()
        self._toast("已停止 " + _ch_key(ch.cfg))
        self._refresh_all()

    def _restart_channel(self):
        ch = self._selected_channel()
        ch.restart()
        self._toast("已重启 " + _ch_key(ch.cfg))
        self._refresh_all()

    def _edit_output(self):
        ch = self._selected_channel()
        OutputDialog(self, _ch_key(ch.cfg))

    # ================================================================ 地址页操作
    def _copy_address(self):
        sel = self.addr_tree.selection()
        if not sel:
            raise RuntimeError("请先选中一行地址")
        key = self.addr_tree.set(sel[0], "ch")
        u = dict(self.addr_map.get(key, {}))
        field = self.copy_field.get()
        mapping = {"组播": "multicast", "单播": "unicast", "HTTP-FLV": "http-flv",
                   "HLS": "hls", "WS-FLV": "ws-flv", "HTTP-TS": "http-ts"}
        if field == "全部":
            text = "\n".join("%s: %s" % (k, v) for k, v in u.items())
        else:
            k = mapping.get(field)
            text = u.get(k, "")
            if not text:
                raise RuntimeError("该通道没有 %s 地址（可能未启用对应输出）" % field)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._toast("已复制 %s 的地址到剪贴板" % key)

    # ================================================================ 播放器入口
    def _addr_selected_key(self):
        """地址页当前选中的通道 key；未选中时回退到第一个有地址的通道。"""
        try:
            sel = self.addr_tree.selection()
            if sel:
                return self.addr_tree.set(sel[0], "ch")
        except Exception:
            pass
        keys = sorted(self.addr_map.keys())
        if not keys:
            raise RuntimeError("还没有运行中的通道，请先在「③ 通道与输出」新增并启动一个通道")
        return keys[0]

    def _open_player(self):
        """打开（或复用）专门播放器窗口。"""
        key = self._addr_selected_key()
        win = getattr(self, "_player", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.key_box.configure(values=sorted(self.addr_map.keys()) or [key])
                    win.key_var.set(key)
                    win._switch()
                    win.lift()
                    return
            except Exception:
                pass
        self._player = PlayerWindow(self, key)

    def _launch_external(self, key):
        """调用本机 ffplay / VLC 拉 HTTP-TS；都没有则复制地址并明确报错。"""
        url = dict(self.addr_map.get(key, {})).get("http-ts", "")
        if not url:
            raise RuntimeError("该通道没有 HTTP-TS 地址（请确认通道已启动且 HTTP 服务已运行）")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        ffplay = _find_ffplay()
        if ffplay:
            # v12：稳定优先参数（适度缓冲 + 断线重连），多流并发时不易卡顿。
            # 极低延迟场景可手动改用 "-fflags nobuffer -flags low_delay"。
            p = subprocess.Popen(
                [ffplay, "-hide_banner", "-loglevel", "error",
                 "-fflags", "+genpts+discardcorrupt", "-rtbufsize", "64M",
                 "-reconnect", "1", "-reconnect_streamed", "1",
                 "-reconnect_delay_max", "3", "-sync", "audio",
                 "-window_title", "AI-VOX3 · " + key, url],
                creationflags=flags)
            # 记录外部播放器进程：退出程序时一并结束，避免关掉主程序后
            # ffplay 窗口残留在任务栏（用户会误认为程序没退干净）。
            self._ext_players = [q for q in getattr(self, "_ext_players", []) if q.poll() is None]
            self._ext_players.append(p)
            self._toast("已用 ffplay 打开 " + key)
            self.log("[播放器] ffplay 打开 %s" % url)
            return
        vlc = _find_vlc()
        if vlc:
            subprocess.Popen([vlc, "--network-caching=300", url],
                             creationflags=flags)
            self._toast("已用 VLC 打开 " + key)
            self.log("[播放器] VLC 打开 %s" % url)
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(url)
        self.log("[播放器] 未找到 ffplay / VLC，已复制地址: %s" % url)
        raise RuntimeError(
            "未找到 ffplay / VLC；已把 HTTP-TS 地址复制到剪贴板。\n\n"
            "解决办法（任选其一）：\n"
            "1) 重新运行安装包 v10.3（已内嵌 ffplay.exe，装完即可直接播放）；\n"
            "2) 把 ffplay.exe 放到本程序所在目录（与 ffmpeg.exe 同级）；\n"
            "3) 安装 VLC 播放器，或用任意支持 HTTP-TS 的播放器粘贴该地址。")

    def _open_external_player(self):
        self._launch_external(self._addr_selected_key())

    # ================================================================ 退出
    def _running_summary(self):
        """返回 (运行中通道数, HTTP 服务是否在跑, 外部播放器数)。"""
        try:
            running = sum(1 for c in self.srv.channels if c.is_running())
        except Exception:
            running = 0
        http_up = bool(getattr(self.srv, "api", None))
        players = len([p for p in getattr(self, "_ext_players", []) if p.poll() is None])
        return running, http_up, players

    def _quit_app(self):
        """显式退出程序：先确认，再停通道/关服务/结束播放器，最后销毁窗口。

        旧版本只有任务栏右键关窗口一条路，最小化后几乎找不到退出方式，
        用户容易以为程序关不掉而强杀进程（留下 ffmpeg 孤儿）。
        """
        running, http_up, players = self._running_summary()
        if running or http_up:
            msg = "当前有 %d 个通道在运行" % running if running else "HTTP 服务仍在运行"
            if players:
                msg += "，另有 %d 个外部播放器窗口" % players
            ok = messagebox.askyesno(
                "退出 AI-VOX3 流媒体服务器",
                "%s。\n\n退出会停止所有通道、关闭 WEB 服务并结束播放器。\n确定要退出吗？" % msg,
                parent=self.root)
            if not ok:
                return
        self._shutdown_all()
        try:
            self.root.destroy()
        except Exception:
            pass
        # Tk 退出后确保进程真正结束（避免 after 链或非守护线程把进程吊住）
        try:
            import sys as _sys
            _sys.exit(0)
        except SystemExit:
            raise

    def _shutdown_all(self):
        """统一清理：监视器 → 播放器 → 通道 → HTTP → 保存配置 → 外部播放器。"""
        try:
            self._stop_all_monitors()
            mv = getattr(self, "matrix_view", None)
            if mv is not None:
                mv.clear_monitors()
        except Exception:
            pass
        try:
            p = getattr(self, "_player", None)
            if p is not None:
                p.close()
        except Exception:
            pass
        try:
            self.srv.stop_all()
        except Exception:
            pass
        try:
            self.srv.stop_http()
        except Exception:
            pass
        try:
            self.srv.save_state()
        except Exception:
            pass
        for q in list(getattr(self, "_ext_players", []) or []):
            try:
                if q.poll() is None:
                    q.terminate()
            except Exception:
                pass
        self._ext_players = []

    def _on_close(self):
        """窗口 ✕：走同一个退出流程（有任务时确认），不再静默直达 destroy。"""
        self._quit_app()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
