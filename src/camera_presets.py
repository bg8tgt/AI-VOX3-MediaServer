#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
camera_presets.py —— 摄像头/采集设备 RTSP 取流地址生成器

覆盖主流安防厂商（海康/大华/宇视/TP-LINK/安讯士/博世/ Honeywell 等），
以及通用 RTSP / ONVIF / GB28181 场景。纯标准库，生成后交给 ffmpeg 拉流。

用法：
  from camera_presets import build_url, PRESETS, quote_credential
  url = build_url("hikvision", ip="192.168.1.64", user="admin", pwd="12345",
                  channel=1, stream="main")
"""
import urllib.parse

# ---------------------------------------------------------------- 预设表
# key: (显示名, 默认端口, 主码流模板, 子码流模板, 说明)
# 模板占位符: {u} 用户 {p} 密码(已URL编码) {ip} {port} {ch} 通道
#             {main} {sub} 厂商自定义码流标识
PRESETS = {
    "hikvision": dict(
        name="海康威视 Hikvision", port=554,
        main="/Streaming/Channels/{ch}01",
        sub="/Streaming/Channels/{ch}02",
        note="通道 ch 主码流=ch01 子码流=ch02；如 101=1通道主码流。",
        alt_main="/h264/ch{ch}/main/av_stream",
        alt_sub="/h264/ch{ch}/sub/av_stream",
    ),
    "dahua": dict(
        name="大华 Dahua", port=554,
        main="/cam/realmonitor?channel={ch}&subtype=0",
        sub="/cam/realmonitor?channel={ch}&subtype=1",
        note="subtype=0 主码流，1 子码流，部分型号支持 2 第三码流。",
    ),
    "uniview": dict(
        name="宇视 Uniview", port=554,
        main="/unicast/c{ch}/s0/live",
        sub="/unicast/c{ch}/s1/live",
        note="NVR 取流：c=通道 s0主码流 s1子码流。IPC 直连可用 /media/video1(主) /media/video2(子)。",
        ipc_main="/media/video1",
        ipc_sub="/media/video2",
    ),
    "tplink": dict(
        name="TP-LINK", port=554,
        main="/stream1", sub="/stream2",
        note="stream1 主码流，stream2 子码流。",
    ),
    "axis": dict(
        name="安讯士 Axis", port=554,
        main="/axis-media/media.amp",
        sub="/axis-media/media.amp?videocodec=h264&resolution=640x480",
        note="可用 resolution / fps / videocodec 查询参数调整。",
    ),
    "bosch": dict(
        name="博世 Bosch", port=554,
        main="/rtspstreamvideo", sub="/rtspstreamvideo?stream=2",
        note="部分型号为 /rtspstream/{streamnumber}。",
    ),
    "honeywell": dict(
        name="霍尼韦尔 Honeywell", port=554,
        main="/Media/Input/{ch}/Video/0", sub="/Media/Input/{ch}/Video/1",
        note="通道从 1 开始。",
    ),
    "samsung": dict(
        name="三星 Samsung / 韩华", port=554,
        main="/profile1/media.smp", sub="/profile2/media.smp",
        note="profile1 主码流，profile2 子码流。",
    ),
    "custom": dict(
        name="自定义 RTSP", port=554,
        main="/", sub="/",
        note="直接填写完整 URL，或在下方写自定义路径模板。",
    ),
}

# 认证类型
AUTH_TYPES = [
    ("basic", "Basic 基本认证"),
    ("digest", "Digest 摘要认证（默认自动）"),
]


def quote_credential(s):
    """对用户名/密码做 URL 编码，避免 @ : / # 破坏 URL 结构。"""
    if s is None:
        return ""
    return urllib.parse.quote(str(s), safe="")


def build_url(brand, ip, user="", pwd="", port=None, channel=1,
              stream="main", scheme="rtsp", use_ipc=False,
              auth="digest", custom_path="", full_url=""):
    """根据厂商预设生成摄像头取流 URL。

    brand: PRESETS 的 key
    ip: 设备 IP
    user/pwd: 凭据（自动 URL 编码）
    port: RTSP 端口，None 用预设默认
    channel: 通道号（从 1 开始）
    stream: "main" 主码流 / "sub" 子码流
    scheme: rtsp / rtsps
    use_ipc: 宇视 IPC 直连模式（用 /media/video1 而非 NVR 通道）
    auth: basic/digest（仅记录，实际交给 ffmpeg 协商；生成 URL 不含认证参数）
    custom_path: custom 品牌时用户填的完整路径
    full_url: 若非空直接原样返回（完全自定义场景）
    """
    if full_url and full_url.strip():
        return full_url.strip()
    if brand not in PRESETS:
        raise ValueError("未知厂商: " + str(brand))
    p = PRESETS[brand]
    pt = int(port or p["port"])
    cred = ""
    if user or pwd:
        cred = quote_credential(user) + (":" + quote_credential(pwd) if pwd else "") + "@"
    if brand == "custom":
        path = custom_path.strip() or "/"
        if path.startswith("rtsp://") or path.startswith("rtsps://") or "://" in path:
            return path  # 已是完整 URL
        if not path.startswith("/"):
            path = "/" + path
        return "%s://%s%s:%d%s" % (scheme, cred, ip, pt, path)
    key = "main" if stream == "main" else "sub"
    tpl = p[key]
    if brand == "uniview" and use_ipc:
        tpl = p["ipc_main" if key == "main" else "ipc_sub"]
    path = tpl.format(ch=int(channel))
    return "%s://%s%s:%d%s" % (scheme, cred, ip, pt, path)


def gb28181_url(ip, port, channel, code, password="", stream="main"):
    """生成国标 GB/T 28181 级联/点流用的 SIP URI（供参考，实际点流走 SIP 信令）。"""
    # 标准格式: sip:通道编码@平台IP:端口
    return "sip:%s@%s:%d" % (code, ip, int(port))


def preset_note(brand):
    return PRESETS.get(brand, {}).get("note", "")


def brand_list():
    """返回可供下拉框使用的 ['显示名', ...] 与 key 顺序一致。"""
    return [v["name"] for v in PRESETS.values()]


def key_by_index(idx):
    keys = list(PRESETS.keys())
    return keys[max(0, min(idx, len(keys) - 1))]


def index_by_key(key):
    keys = list(PRESETS.keys())
    return keys.index(key) if key in keys else 0


if __name__ == "__main__":
    tests = [
        dict(brand="hikvision", ip="192.168.1.64", user="admin", pwd="abc@123", channel=1, stream="main"),
        dict(brand="hikvision", ip="192.168.1.64", user="admin", pwd="abc@123", channel=17, stream="sub"),
        dict(brand="dahua", ip="192.168.1.108", user="admin", pwd="admin123", channel=1, stream="main"),
        dict(brand="uniview", ip="192.168.1.200", user="admin", pwd="12345", channel=2, stream="main"),
        dict(brand="uniview", ip="192.168.1.201", user="admin", pwd="12345", channel=1, stream="main", use_ipc=True),
        dict(brand="tplink", ip="192.168.1.50", user="admin", pwd="123456", channel=1, stream="sub"),
    ]
    for t in tests:
        print("%-12s %s" % (t["brand"], build_url(**t)))
