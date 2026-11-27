#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
formats.py —— v6 推流 / 取流格式规范与地址簿

把"推送什么格式、从哪里取流、用什么播放器、命令怎么写"全部显式给出：
  · INPUT_FORMATS   输入采集源（6 类）的 URL/设备格式与前置条件
  · CAMERA_FORMATS  海康/宇视/大华/TP-LINK 等厂商 RTSP 取流 URL 模板
  · PULL_FORMATS    本服务器对外提供的取流格式（HTTP-FLV/WS-FLV/HTTP-TS/HLS/UDP组播/单播/RTMP/SRT/NDI）
  · PUSH_FORMATS    服务器主动推流格式（RTMP/SRT/UDP组播单播/NDI/录制）
  · PLAYER_COMMANDS VLC / ffplay / ffmpeg / OBS / 网页播放器 的现成命令
  · describe_channel(cfg, ip, port) → 该通道的完整地址簿（WEB 与软件端共用）
  · reference_text() → 可直接贴进使用说明的纯文本格式手册
"""
from collections import OrderedDict

try:
    from camera_presets import PRESETS
except Exception:
    PRESETS = {}

SERVER_VERSION = "v7"

# ---------------------------------------------------------------- 输入源格式
INPUT_FORMATS = [
    dict(id="test", name="1kHz 测试流", syntax="lavfi: testsrc2 + sine=frequency=1000",
         params="width / height / fps / vbitrate",
         require="ffmpeg(libx264 或 h264_nvenc) + aac",
         note="彩条视频 + 1kHz 正弦音，无需任何硬件，用于验证链路"),
    dict(id="capture", name="本机摄像头 / 采集卡 / HDMI",
         syntax="-f dshow -i video=<设备名> [-f dshow -i audio=<麦克风名>]",
         params="vdevice / mic；无音频时自动补 anullsrc",
         require="DirectShow 视频输入设备（USB 摄像头、采集卡、HDMI 采集棒）",
         note="设备名必须与 ffmpeg -list_devices 输出完全一致，可用「自动探测」下拉选择"),
    dict(id="screen", name="电脑屏幕截屏",
         syntax="-f gdigrab -i desktop | -i title=<窗口标题> | -offset_x X -offset_y Y -video_size WxH -i desktop",
         params="screen_mode=desktop/window/region；screen_region=x,y,w,h；screen_audio",
         require="ffmpeg gdigrab（Windows 桌面会话）",
         note="区域采集坐标从主屏左上角算；跨屏需用负偏移或全屏"),
    dict(id="camera", name="网络摄像头 / NVR (RTSP)",
         syntax="rtsp://<用户名>:<密码>@<IP>:<端口>/<厂商路径>",
         params="brand / ip / user / pwd / rtsp_port / channel / stream_type / use_ipc",
         require="ffmpeg RTSP(默认 TCP 传输)；密码含 @ : / # 需 URL 编码（本程序自动处理）",
         note="海康/宇视/大华/TP-LINK 等预设见下方 CAMERA_FORMATS"),
    dict(id="ndi", name="NDI 网络源",
         syntax="-f dshow -i video=NDI Webcam Video N  （或完整 NDI 源名）",
         params="ndi_device / ndi_audio",
         require="NDI Runtime（本机已装 NDI 6 Tools）+ NDI Webcam DirectShow 组件",
         note="来源可为 OBS(obs-ndi) / vMix / 三洋 PTZ / NDI 编码器"),
    dict(id="url", name="通用网络拉流（转发/转播）",
         syntax="rtmp:// | rtsp:// | http(s)://…m3u8 | http://…flv | udp://@组播:端口 | srt://host:port",
         params="url（单个完整地址）",
         require="ffmpeg 对应协议支持；跨协议转封装自动完成",
         note="SRS/ZLMediaKit/抖音/YouTube/OBS 的输出流都可直接作为输入再分发"),
]

# ---------------------------------------------------------------- 摄像头厂商 URL 格式
def camera_formats():
    out = []
    for key, p in PRESETS.items():
        out.append(OrderedDict([
            ("brand", key), ("name", p.get("name", key)), ("port", p.get("port", 554)),
            ("main", "rtsp://user:pwd@IP:%d%s" % (p.get("port", 554), p.get("main", "/"))),
            ("sub", "rtsp://user:pwd@IP:%d%s" % (p.get("port", 554), p.get("sub", "/"))),
            ("ipc_main", ("rtsp://user:pwd@IP:%d%s" % (p.get("port", 554), p["ipc_main"])) if p.get("ipc_main") else ""),
            ("ipc_sub", ("rtsp://user:pwd@IP:%d%s" % (p.get("port", 554), p["ipc_sub"])) if p.get("ipc_sub") else ""),
            ("alt_main", ("rtsp://user:pwd@IP:%d%s" % (p.get("port", 554), p["alt_main"])) if p.get("alt_main") else ""),
            ("note", p.get("note", "")),
        ]))
    return out


# ---------------------------------------------------------------- 取流格式（对外提供）
PULL_FORMATS = [
    dict(id="http-flv", name="HTTP-FLV", template="http://<IP>:<HTTP端口>/<app>/<stream>.flv",
         container="FLV", codec="H.264 + AAC", latency="1~3s",
         players="VLC / ffplay / OBS媒体源 / flv.js / jessibuca / 大部分国内直播软件",
         note="最通用；浏览器需 flv.js/jessibuca 播放，非原生 <video>"),
    dict(id="ws-flv", name="WS-FLV (WebSocket)", template="ws://<IP>:<HTTP端口>/<app>/<stream>.flv",
         container="FLV over WebSocket", codec="H.264 + AAC", latency="1~3s",
         players="flv.js / jessibuca / 网页播放器",
         note="专供网页；与 HTTP-FLV 同一端口同一流"),
    dict(id="http-ts", name="HTTP-TS", template="http://<IP>:<HTTP端口>/<app>/<stream>.ts",
         container="MPEG-TS (188B)", codec="H.264 + AAC", latency="低",
         players="VLC / ffplay / ffmpeg / 接收端软件",
         note="原始 TS 流，适合机顶盒、组播网关、录制"),
    dict(id="hls", name="HLS", template="http://<IP>:<HTTP端口>/<app>/<stream>/index.m3u8",
         container="m3u8 + .ts 切片", codec="H.264 + AAC", latency="3~10s",
         players="Safari / VLC / ffplay / hls.js / 手机浏览器 / 微信",
         note="兼容性最好，延迟较高；切片目录由服务器自动生成"),
    dict(id="udp-multicast", name="UDP 组播", template="udp://@<组播组>:<端口>",
         container="MPEG-TS (1316B/包 = 188×7)", codec="H.264 + AAC", latency="最低",
         players="VLC / ffplay / 本套件接收端 / IPTV 机顶盒 / 局域网一对多",
         note="239.x.x.x 为本地管理组播；TTL 默认 1，跨网段需调大并开启交换机 IGMP"),
    dict(id="udp-unicast", name="UDP 单播", template="udp://<目标IP>:<端口>",
         container="MPEG-TS (1316B/包)", codec="H.264 + AAC", latency="最低",
         players="VLC / ffplay / 本套件接收端",
         note="由服务器主动推给指定目标；目标需先监听该端口；可填多个逗号分隔"),
    dict(id="rtsp-out", name="RTSP 拉流（摄像头/第三方）",
         template="rtsp://user:pwd@<IP>:554/<路径>",
         container="RTP/RTSP", codec="由源决定", latency="低",
         players="VLC / ffplay / 本服务器 url 输入",
         note="这是「从摄像头/别的服务器取流」的格式，不是本服务器对外输出"),
    dict(id="rtmp-out", name="RTMP 拉流（第三方服务器）",
         template="rtmp://<host>:1935/<app>/<stream>",
         container="FLV over RTMP", codec="H.264 + AAC", latency="1~3s",
         players="VLC / ffplay / OBS / 本服务器 url 输入",
         note="从 SRS/ZLMediaKit/直播平台取流时使用"),
    dict(id="srt-out", name="SRT 拉流",
         template="srt://<host>:<port>?mode=caller&latency=200",
         container="MPEG-TS over SRT", codec="H.264 + AAC", latency="可配",
         players="ffplay(libsrt) / OBS / 本服务器 url 输入",
         note="公网长距离抗抖动；需对端 SRT listener"),
    dict(id="ndi-out", name="NDI 源（本服务器输出）", template="<NDI 源名称>（不是 URL）",
         container="NDI", codec="NDI 视频帧", latency="极低",
         players="OBS(obs-ndi) / vMix / NDI Studio Monitor / TriCaster",
         note="需在 OBS/vMix 里按「源名称」搜索，不是地址栏输入"),
]

# ---------------------------------------------------------------- 推流格式（主动推送）
PUSH_FORMATS = [
    dict(id="multicast", name="UDP 组播推送", template="udp://@<组播组>:<端口>",
         params="group / port / iface / ttl", codec="H.264+AAC in MPEG-TS",
         note="服务器主动发；接收端 join 组播组即可，无需握手"),
    dict(id="unicast", name="UDP 单播推送", template="udp://<目标IP>:<目标端口>",
         params="unicast（可多个：IP:端口,IP:端口）", codec="H.264+AAC in MPEG-TS",
         note="目标必须先监听；适合点对点或跨网段无组播环境"),
    dict(id="rtmp", name="RTMP 推流", template="rtmp://<host>:1935/<app>/<stream>",
         params="rtmp_url", codec="FLV / H.264+AAC",
         note="推给 SRS / ZLMediaKit / Nginx-RTMP / 斗鱼 / 抖音直播伴侣 / B站等；OBS 也可拉同一地址"),
    dict(id="srt", name="SRT 推流", template="srt://<host>:<port>?mode=caller&latency=200",
         params="srt_url", codec="MPEG-TS over SRT",
         note="对端需以 listener 模式先启动；latency 单位 ms，建议 200~1000"),
    dict(id="ndi", name="NDI 发送", template="<NDI 源名称>",
         params="ndi_name", codec="NDI (BGRX 帧)",
         note="OBS/vMix 通过 NDI 发现，直接作为节目源嵌入直播转播"),
    dict(id="record", name="本地录制", template="<磁盘路径>\\<名称>.ts",
         params="record_path", codec="MPEG-TS H.264+AAC",
         note="原样落盘，可用 ffmpeg/VLC 直接播放或无损转封装 MP4"),
]

# ---------------------------------------------------------------- 播放器命令
def player_commands(pull_url, push_url=""):
    """返回 {工具: 命令}。"""
    cmds = OrderedDict()
    cmds["VLC 播放"] = 'vlc --network-caching=300 "%s"' % pull_url
    cmds["ffplay 低延迟"] = 'ffplay -fflags nobuffer -flags low_delay "%s"' % pull_url
    cmds["ffmpeg 录制"] = 'ffmpeg -i "%s" -c copy record.mp4' % pull_url
    cmds["ffmpeg 探测"] = 'ffprobe -v error -show_entries stream=codec_name,width,height -of default=nw=1 "%s"' % pull_url
    cmds["ffplay 组播"] = 'ffplay -fflags nobuffer "udp://@<组播组>:<端口>"（见地址簿 udp-multicast）'
    cmds["ffmpeg 推 RTMP"] = 'ffmpeg -re -i <输入文件或设备> -c:v libx264 -preset veryfast -c:a aac -f flv "rtmp://127.0.0.1:1935/live/livestream"'
    cmds["ffmpeg 推 SRT"] = 'ffmpeg -re -i <输入> -c copy -f mpegts "srt://127.0.0.1:9000?mode=caller&latency=200"'
    cmds["ffmpeg 推组播"] = 'ffmpeg -re -i <输入> -c copy -f mpegts "udp://239.255.43.101:6001?pkt_size=1316"'
    if push_url:
        cmds["本通道当前推流"] = push_url
    cmds["OBS 媒体源"] = 'OBS → 来源 → + → 媒体源 → 取消「本地文件」→ 输入: %s' % pull_url
    cmds["OBS 自定义RTMP"] = 'OBS → 设置 → 推流 → 自定义 → 服务器 rtmp://<host>/live → 串流密钥 <stream>'
    cmds["网页播放器"] = '通用播放器直接打开 %s（HTTP-TS）；网页内嵌才需要 flv.js / hls.js' % pull_url
    return cmds


def describe_channel(cfg, ip, http_port):
    """生成一条通道的完整地址簿：取流 / 推流 / 命令 / 说明。WEB 与软件端共用。"""
    app = cfg.get("app", "live")
    stream = cfg.get("stream", "ch1")
    outs = cfg.get("outputs", []) or []
    base = "http://%s:%d/%s/%s" % (ip, int(http_port), app, stream)
    pull = OrderedDict()
    # HTTP-TS 恒可用（TS 总线是所有输出的基础），无预热、最通用，放第一位作推荐。
    # v8.8：HTTP-FLV / WS-FLV / HLS 改为「按需懒启动」，首次拉取时服务端自动拉起
    # 转封装，三种 HTTP 协议始终全部列出——用户不会因为没勾 flv/hls 就拉不到。
    pull["http-ts"] = base + ".ts"
    pull["http-flv"] = base + ".flv"
    pull["ws-flv"] = "ws://%s:%d/%s/%s.flv" % (ip, int(http_port), app, stream)
    pull["hls"] = base + "/index.m3u8"
    if "multicast" in outs or "both" in outs:
        pull["udp-multicast"] = "udp://@%s:%d" % (cfg.get("group", "239.255.43.100"), int(cfg.get("port", 6001)))
    if "unicast" in outs or "both" in outs:
        pull["udp-unicast"] = "udp://%s" % (cfg.get("unicast", "127.0.0.1:6101").split(",")[0].strip())

    push = OrderedDict()
    if "multicast" in outs:
        push["UDP 组播"] = "udp://@%s:%d  (TTL=%s, 网卡=%s)" % (
            cfg.get("group", "239.255.43.100"), int(cfg.get("port", 6001)),
            cfg.get("ttl", 1), cfg.get("iface") or "自动")
    if "unicast" in outs:
        push["UDP 单播"] = ", ".join("udp://" + x.strip() for x in str(cfg.get("unicast", "")).split(",") if x.strip())
    if "rtmp" in outs and cfg.get("rtmp_url"):
        push["RTMP"] = cfg["rtmp_url"]
    if "srt" in outs and cfg.get("srt_url"):
        push["SRT"] = cfg["srt_url"]
    if "ndi" in outs:
        push["NDI"] = cfg.get("ndi_name", "AI-VOX3") + "  (按源名在 OBS/vMix 中发现)"
    if "record" in outs:
        push["录制"] = cfg.get("record_path") or "<临时目录>/%s.ts" % stream
    if "flv" in outs:
        push["HTTP-FLV 对外"] = base + ".flv (服务器提供，无需外推)"
    if "hls" in outs:
        push["HLS 对外"] = base + "/index.m3u8 (服务器提供)"

    main_pull = pull["http-ts"]
    return OrderedDict([
        ("key", "%s/%s" % (app, stream)),
        ("recommended", main_pull),
        ("app", app), ("stream", stream),
        ("input", OrderedDict([("source", cfg.get("source", "test")),
                               ("url", cfg.get("url") or cfg.get("camera_url") or ""),
                               ("device", cfg.get("vdevice") or cfg.get("ndi_device") or "")])),
        ("outputs", list(outs)),
        ("pull", pull),
        ("push", push),
        ("format", OrderedDict([("container", "MPEG-TS / FLV / HLS"),
                                ("video", "%s %dx%d@%dfps %dkbps" % (cfg.get("vcodec", "libx264"),
                                                                      int(cfg.get("width", 1280)),
                                                                      int(cfg.get("height", 720)),
                                                                      int(cfg.get("fps", 25)),
                                                                      int(cfg.get("vbitrate", 2000)))),
                                ("audio", "AAC 48kHz 2ch 128kbps")])),
        ("commands", player_commands(main_pull)),
        ("rest_api", OrderedDict([
            ("getMediaList", "http://%s:%d/index/api/getMediaList" % (ip, int(http_port))),
            ("getStreamUrl", "http://%s:%d/index/api/getStreamUrl?app=%s&stream=%s" % (ip, int(http_port), app, stream)),
            ("getChannelInfo", "http://%s:%d/index/api/getChannelInfo?key=%s/%s" % (ip, int(http_port), app, stream)),
        ])),
    ])


def reference_text():
    """纯文本格式手册：UI 展示 / 使用说明 / REST API 共用。"""
    L = []
    L.append("=" * 78)
    L.append("AI-VOX3 %s 推流 / 取流格式规范（完整手册）" % SERVER_VERSION)
    L.append("=" * 78)
    L.append("")
    L.append("【一、输入采集：把这些格式的流「抓」进服务器】")
    for f in INPUT_FORMATS:
        L.append("  ● %-22s %s" % (f["name"], f["syntax"]))
        L.append("      参数: %s" % f["params"])
        L.append("      前提: %s" % f["require"])
        L.append("      说明: %s" % f["note"])
    L.append("")
    L.append("【二、海康 / 宇视 / 大华 等摄像头 RTSP 取流 URL 格式】")
    L.append("  通用: rtsp://<用户名>:<URL编码密码>@<IP>:<RTSP端口>/<厂商路径>")
    L.append("  密码含 @ : / # ? 等字符必须百分号编码（本程序自动生成时已处理）")
    L.append("  码流: 主码流清晰但带宽高，子码流用于多画面/低带宽")
    for c in camera_formats():
        L.append("  ● %s (默认端口 %d)" % (c["name"], c["port"]))
        L.append("      主: %s" % c["main"])
        L.append("      子: %s" % c["sub"])
        if c.get("ipc_main"):
            L.append("      IPC直连: %s / %s" % (c["ipc_main"], c.get("ipc_sub", "")))
        if c.get("alt_main"):
            L.append("      旧固件: %s" % c["alt_main"])
        if c.get("note"):
            L.append("      备注: %s" % c["note"])
    L.append("")
    L.append("【三、服务器对外提供的取流格式（别人来拉）】")
    for f in PULL_FORMATS:
        L.append("  ● %-18s %s" % (f["name"], f["template"]))
        L.append("      封装/编码: %s / %s   延迟: %s" % (f["container"], f["codec"], f["latency"]))
        L.append("      可用播放器: %s" % f["players"])
        L.append("      说明: %s" % f["note"])
    L.append("")
    L.append("【四、服务器主动推流格式（推给别人 / 嵌入直播软件）】")
    for f in PUSH_FORMATS:
        L.append("  ● %-18s %s" % (f["name"], f["template"]))
        L.append("      参数: %s   编码: %s" % (f["params"], f["codec"]))
        L.append("      说明: %s" % f["note"])
    L.append("")
    L.append("【五、现成命令（复制即可用）】")
    for k, v in player_commands("http://127.0.0.1:8090/live/ch1.flv").items():
        L.append("  %-14s %s" % (k, v))
    L.append("")
    L.append("【六、国内常见组合】")
    L.append("  · 海康摄像头 → 本服务器(组播+HTTP-FLV) → VLC/网页大屏/录像机")
    L.append("  · OBS/vMix → NDI → 本服务器 → RTMP 推流到 B站/抖音/SRS")
    L.append("  · SRS/ZLMediaKit 的 RTMP/HTTP-FLV → 本服务器(url 输入) → 局域网组播")
    L.append("  · 采集卡 HDMI(导播台/医疗影像) → 本服务器 → 组播 + 本地 TS 录制")
    L.append("  · 屏幕 PPT → 本服务器 → HLS(手机/微信) + NDI(导播)")
    L.append("  · GB28181 设备：先由 GB28181 平台(如 ZLM/WVP) 转成 RTSP/RTMP，再用本服务器 url 输入")
    L.append("")
    L.append("=" * 78)
    L.append("【七、v7 转发矩阵：输入 × 输出 支持度（详见 matrix_text()）】")
    L.append("=" * 78)
    L.append(matrix_text())
    return "\n".join(L)


def api_reference():
    """结构化格式清单，供 REST API / WEB 大屏使用。"""
    return OrderedDict([
        ("version", SERVER_VERSION),
        ("inputs", INPUT_FORMATS),
        ("cameras", camera_formats()),
        ("pull", PULL_FORMATS),
        ("push", PUSH_FORMATS),
        ("commands", player_commands("http://<IP>:<端口>/<app>/<stream>.flv")),
        ("text", reference_text()),
    ])


# ================================================================ v7 转发矩阵（增量追加，以上 v6 函数全部保留）
# 架构前提：任何输入先统一成一路 H.264+AAC 的 MPEG-TS「总线流」，再由该总线扇出到各输出。
#   native      = TS 进 TS 出，全程流拷贝/转封装，零重编码
#   transcode   = 发生一次或多次编码/重封装/解码回帧，可行但有 CPU 与参数代价
#   unsupported = 该直连不提供（见逐格 note），需换用其它输入或输出

# 输入矩阵行（6 类采集源 + relay 级联中继 = 7 行）
INPUT_MATRIX_ROWS = [
    dict(id="test",    name="1kHz 测试流",        format="lavfi testsrc2+sine",       container="原始帧",
         note="ffmpeg 生成彩条+1kHz 正弦音原始帧，无外部硬件，用于验证链路"),
    dict(id="capture", name="摄像头/采集卡/HDMI", format="dshow",                     container="原始帧",
         note="DirectShow 采集原始帧，设备名须与 -list_devices 一致，无 mic 时补 anullsrc"),
    dict(id="screen",  name="屏幕截屏",           format="gdigrab",                   container="原始帧",
         note="桌面/窗口/区域原始位图帧，screen_audio 决定是否带系统音"),
    dict(id="camera",  name="网络摄像头/NVR",     format="rtsp",                      container="RTP(H.264/H.265)",
         note="厂商 RTSP 流多为 H.264、部分 H.265，需统一分辨率/GOP/去 B 帧后编码"),
    dict(id="ndi",     name="NDI 网络源",         format="ndi / dshow(NDI Webcam)",   container="NDI 原始帧",
         note="OBS/vMix/PTZ 的 NDI 原始帧，需 NDI Runtime 与 DirectShow NDI 组件"),
    dict(id="url",     name="通用网络拉流",       format="rtmp/rtsp/hls/flv/udp/srt", container="FLV/TS 等",
         note="第三方已编码流，通常已是 H.264+AAC，可流拷贝进统一 TS 总线"),
    dict(id="relay",   name="级联中继",           format="http-ts/udp/http-flv",      container="MPEG-TS",
         note="从上游通道或上游 URL 拉取的 H.264+AAC TS，可近乎零损耗复用"),
]

# 输出矩阵列（8 类）
OUTPUT_MATRIX_COLS = [
    dict(id="multicast", name="UDP 组播",  protocol="UDP / MPEG-TS",  note="总线 TS 原样发往组播组，接收端 join 即可，零二次编码"),
    dict(id="unicast",   name="UDP 单播",  protocol="UDP / MPEG-TS",  note="总线 TS 原样推给指定目标，目标需先监听，零二次编码"),
    dict(id="flv",       name="HTTP-FLV",  protocol="HTTP / FLV",     note="把 H.264+AAC 从 TS 重新封装为 FLV 标签，码流不变"),
    dict(id="hls",       name="HLS",       protocol="HTTP / m3u8+ts", note="TS 切片成 m3u8 + .ts 分段，需可写切片目录与 hls_time"),
    dict(id="rtmp",      name="RTMP 推流", protocol="RTMP / FLV",     note="重封装为 FLV over RTMP 并推给 rtmp_url，需目标服务器"),
    dict(id="srt",       name="SRT 推流",  protocol="SRT / MPEG-TS",  note="TS 经 SRT 协议封装，需 libsrt、对端 listener 与 latency"),
    dict(id="ndi",       name="NDI 发送",  protocol="NDI",            note="须把 TS 解码回原始帧再经 NDI SDK 发送，需 NDI Runtime 与 ndi_name"),
    dict(id="record",    name="本地录制",  protocol="文件 / MPEG-TS", note="总线 TS 原样落盘 .ts，零二次编码，可无损转封装 MP4"),
]

# 输入侧：进入统一 H.264+AAC MPEG-TS 总线的方式
#   raw   = 原始帧 / 需重编码的编码流，必须先编码（encode）
#   coded = 已是 H.264+AAC（或可仅转封装），可流拷贝（copy）
_INPUT_BUS_KIND = {
    "test": "raw", "capture": "raw", "screen": "raw", "camera": "raw", "ndi": "raw",
    "url": "coded", "relay": "coded",
}

# 输出侧：从统一 TS 总线到目标的处理
#   ts      = TS 直通（native 候选）
#   remux   = 换容器 / 切片 / 协议封装（transcode，不重编码）
#   reframe = 解码回原始帧（NDI，transcode 或 unsupported）
_OUTPUT_BUS_KIND = {
    "multicast": "ts", "unicast": "ts", "record": "ts",
    "flv": "remux", "hls": "remux", "rtmp": "remux", "srt": "remux",
    "ndi": "reframe",
}

# 输入侧短语：进总线要做什么、需要哪些编码参数
_IN_PHRASE = {
    "raw": "输入为原始帧，须先编码为 H.264(libx264/h264_nvenc，按 width/height/fps/vbitrate) + AAC(48kHz/2ch/128kbps) 的 MPEG-TS 总线流",
    "url": "输入为第三方已编码流(rtmp/rtsp/hls/flv/udp/srt)，通常已是 H.264+AAC，可 -c copy 或仅 -f mpegts 转封装进总线（编码不符时自动重编码）",
    "relay": "输入为上游通道/URL 的 H.264+AAC MPEG-TS，可流拷贝进统一总线，无需重编码",
}

# 输出侧短语：从总线到目标要做什么、需要哪些参数
_OUT_PHRASE = {
    "multicast": "输出按 group/port/ttl 以 UDP 组播原样发送总线 TS，接收端 join 组播组，零二次编码",
    "unicast": "输出按 unicast(IP:端口，可多个逗号分隔) 以 UDP 单播原样推送总线 TS，目标需先监听，零二次编码",
    "record": "输出按 record_path 把总线 TS 原样落盘为 .ts，零二次编码，可无损转封装 MP4",
    "flv": "输出把 H.264+AAC 从 TS 重新封装为 FLV 标签(HTTP-FLV/ws-flv)，码流不变，需对外 HTTP 端口",
    "hls": "输出把 TS 切为 m3u8 + .ts 分段(hls_time 建议 2s)，需可写切片目录，兼容性好但延迟 3~10s",
    "rtmp": "输出重封装为 FLV over RTMP 并主动推给 rtmp_url，需目标服务器(SRS/ZLM/平台)在线",
    "srt": "输出以 TS over SRT 封装推给 srt_url，需 ffmpeg libsrt、对端 listener 先启动、latency=200~1000ms",
    "ndi": "输出须把总线 TS 解码回原始视频帧再经 NDI SDK 发送，需 NDI Runtime 与 ndi_name(按源名被发现)",
}


def _in_phrase(in_id):
    if in_id == "url":
        return _IN_PHRASE["url"]
    if in_id == "relay":
        return _IN_PHRASE["relay"]
    return _IN_PHRASE["raw"]


def _cell(in_id, out_id):
    """按真实架构判定单格：返回 {in, out, support, note}。"""
    bus = _INPUT_BUS_KIND[in_id]
    kind = _OUTPUT_BUS_KIND[out_id]
    if kind == "reframe":
        if bus == "coded":
            support = "unsupported"
            reason = "→ unsupported：远端/中继来源不做 NDI 直出(解码回帧带来延迟与音画同步风险)，建议改用原生 NDI 输入或 TS/FLV 输出；以程序内实际接口为准"
        else:
            support = "transcode"
            reason = "→ transcode：需解码回原始帧，双重编解码且依赖 NDI Runtime"
    elif kind == "ts" and bus == "coded":
        support = "native"
        reason = "→ native：TS 进 TS 出，全程流拷贝/转封装，零重编码"
    elif kind == "remux" and bus == "coded":
        support = "transcode"
        reason = "→ transcode：需向目标容器重封装/切片，不重编码但需额外处理"
    elif kind == "remux" and bus == "raw":
        support = "transcode"
        reason = "→ transcode：输入编码 + 输出重封装，两段处理"
    else:  # ts × raw
        support = "transcode"
        reason = "→ transcode：输入侧发生一次真实编码(H.264+AAC)"
    note = "%s；%s。%s" % (_in_phrase(in_id), _OUT_PHRASE[out_id], reason)
    return {"in": in_id, "out": out_id, "support": support, "note": note}


def format_matrix():
    """输入 × 输出 转发矩阵：返回 {"inputs","outputs","cells"}，cells 共 7×8=56 格。"""
    inputs = [dict(r) for r in INPUT_MATRIX_ROWS]
    outputs = [dict(c) for c in OUTPUT_MATRIX_COLS]
    cells = [_cell(r["id"], c["id"]) for r in inputs for c in outputs]
    return {"inputs": inputs, "outputs": outputs, "cells": cells}


def api_format_matrix():
    """供 REST /index/api/getFormatMatrix 直接返回；与 format_matrix() 同一结构，纯 dict/list/str，可 json.dumps。"""
    return format_matrix()


_MARK = {"native": "●", "transcode": "◐", "unsupported": "○"}


def matrix_text():
    """纯文本转发矩阵表：行=输入、列=输出，符号 ●(native) ◐(transcode) ○(unsupported)，带图例与逐格说明。"""
    m = format_matrix()
    inputs, outputs, cells = m["inputs"], m["outputs"], m["cells"]
    by_cell = {(c["in"], c["out"]): c for c in cells}
    L = []
    L.append("=" * 78)
    L.append("AI-VOX3 v7 转发矩阵：输入 × 输出 支持度（%d 输入 × %d 输出 = %d 格）"
             % (len(inputs), len(outputs), len(cells)))
    L.append("=" * 78)
    L.append("图例： ● native(TS 直通/流拷贝，零重编码)   ◐ transcode(编码/重封装/解码回帧)   ○ unsupported(不提供该直连)")
    L.append("架构：所有输入先统一编码成 H.264+AAC 的 MPEG-TS 总线流，再由总线扇出到各输出。")
    L.append("")
    L.append("输出列编号：")
    for i, c in enumerate(outputs, 1):
        L.append("  [%d] %-10s %-14s %s" % (i, c["id"], c["name"], c["protocol"]))
    L.append("")
    L.append("矩阵表（行=输入，每行 8 个符号依次对应 [1]~[8]）：")
    L.append("  列号:        " + "   ".join(str(i) for i in range(1, len(outputs) + 1)))
    for r in inputs:
        marks = "   ".join(_MARK[by_cell[(r["id"], c["id"])]["support"]] for c in outputs)
        L.append("  %-14s %s" % (r["name"], marks))
    L.append("")
    L.append("逐格说明（行 / 列 · 符号 support：为什么 / 需要什么编码参数）：")
    for r in inputs:
        L.append("  ◆ %s（%s / %s）" % (r["name"], r["id"], r["format"]))
        for c in outputs:
            cell = by_cell[(r["id"], c["id"])]
            L.append("     %s %-10s %s" % (_MARK[cell["support"]], c["id"], cell["note"]))
    L.append("")
    L.append("汇总： " + "   ".join("%s=%d" % (k, sum(1 for c in cells if c["support"] == k))
                                    for k in ("native", "transcode", "unsupported")))
    return "\n".join(L)


if __name__ == "__main__":
    print(reference_text())
