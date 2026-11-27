# -*- coding: utf-8 -*-
"""verify_lite_engine.py —— AI-VOX3 后端引擎独立验证（无 GUI，纯标准库 + 项目模块）。

真实验证：多通道并发、组播 + 单播同步出流，检查 MPEG-TS 同步字节 0x47。
每项打印 PASS / FAIL / SKIP；单步异常不影响后续步骤；总时长控制在 30 秒内。

用法：
    D:/Users/Administrator/AppData/Local/Programs/Python/Python313/python.exe verify_lite_engine.py
"""
import os
import sys
import time
import socket
import struct

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# ---------------------------------------------------------------- 计数器
PASS = FAIL = SKIP = 0
T0 = time.time()

# 验证用地址（高位不常用端口，避免与 UI 演示冲突）
CH_SPECS = [
    {"index": 1, "stream": "ch1", "group": "239.255.43.201", "mport": 16001, "unicast": "127.0.0.1:16101", "uport": 16101},
    {"index": 2, "stream": "ch2", "group": "239.255.43.202", "mport": 16002, "unicast": "127.0.0.1:16102", "uport": 16102},
]
WAIT_START = 5.0     # 等 ffmpeg 起流
RECV_TIMEOUT = 5.0   # 单路收包超时


def check(name, ok, extra=""):
    global PASS, FAIL
    ok = bool(ok)
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                         ("  | " + str(extra)) if extra else ""))
    PASS += 1 if ok else 0
    FAIL += 0 if ok else 1


def skip(name, reason=""):
    global SKIP
    print("[SKIP] %s%s" % (name, ("  | " + str(reason)) if reason else ""))
    SKIP += 1


def make_mcast_rx(group, port, iface):
    """组播接收：绑 INADDR_ANY + 加入成员关系（Windows 要求绑任意地址）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("", port))
    mreq = struct.pack("=4s4s", socket.inet_aton(group), socket.inet_aton(iface))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
    s.settimeout(RECV_TIMEOUT)
    return s


def make_unicast_rx(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", port))
    s.settimeout(RECV_TIMEOUT)
    return s


def recv_verify(sock, label):
    """收包并校验 MPEG-TS 同步字节。返回 (ok, packets, total_bytes, first_hex, detail)。"""
    packets = 0
    total = 0
    first = None
    detail = ""
    deadline = time.time() + RECV_TIMEOUT
    while time.time() < deadline:
        try:
            data, _addr = sock.recvfrom(65535)
        except socket.timeout:
            detail = "超时未收到包"
            break
        except Exception as e:
            detail = "recv 异常: %r" % (e,)
            break
        if not data:
            continue
        packets += 1
        total += len(data)
        if first is None:
            first = data[0]
        b0 = data[0]
        b188 = data[188] if len(data) > 188 else None
        ts_ok = (b0 == 0x47) and (b188 is None or b188 == 0x47)
        detail = "首字节=0x%02X, 偏移188=0x%02X, 包长=%d, TS同步=%s" % (
            b0, (b188 if b188 is not None else 0), len(data), "OK" if ts_ok else "BAD")
        if ts_ok:
            return True, packets, total, first, detail
    return False, packets, total, first, detail


ffmpeg = ""
iface = "127.0.0.1"
srv = None
logs = []
socks = []          # (label, socket)
channel_pids = []   # 记录起来的编码子进程

print("=" * 72)
print("AI-VOX3 后端引擎验证  verify_lite_engine.py")
print("=" * 72)

# ---------------------------------------------------------------- 1 环境
try:
    import av_server
    ffmpeg = av_server.find_ffmpeg() or ""
    iface = av_server.auto_iface_ip() or "127.0.0.1"
    ok = bool(ffmpeg) and os.path.exists(ffmpeg)
    check("[环境] ffmpeg 探测", ok, ffmpeg or "未找到")
    print("       [信息] 本机组播网卡 iface=%s" % iface)
except Exception as e:
    check("[环境] ffmpeg 探测", False, repr(e))

# ---------------------------------------------------------------- 2 构建
try:
    import zlm_server
    srv = zlm_server.MediaServer(http_port=18090, on_log=logs.append)
    try:
        srv.store.data["auto_save"] = False   # 不污染用户配置文件
    except Exception:
        pass
    check("[构建] MediaServer(http_port=18090) 实例化", srv is not None,
          "channels=%d, 未启动 HTTP(避免端口冲突)" % (len(srv.channels) if srv else -1))
except Exception as e:
    check("[构建] MediaServer 实例化", False, repr(e))

# ---------------------------------------------------------------- 3 来源
sid_test = sid_capture = sid_screen = ""
try:
    if srv is None:
        raise RuntimeError("server 未构建")
    r1 = srv.add_source({"type": "test", "name": "验证-测试源",
                         "cfg": {"width": 320, "height": 180, "fps": 15,
                                 "vbitrate": 500, "source": "test"}})
    r2 = srv.add_source({"type": "capture", "name": "验证-采集源",
                         "device": "虚拟采集设备", "cfg": {}})
    r3 = srv.add_source({"type": "screen", "name": "验证-屏幕源",
                         "cfg": {"screen_mode": "desktop"}})
    sid_test, e1 = r1
    sid_capture, e2 = r2
    sid_screen, e3 = r3
    ids = [sid_test, sid_capture, sid_screen]
    ok = all(ids) and len(set(ids)) == 3
    check("[来源] 新增 test/capture/screen 三类来源且 id 唯一非空", ok,
          "ids=%s errs=%s" % (ids, [e1, e2, e3]))
except Exception as e:
    check("[来源] 新增三类来源", False, repr(e))

# ---------------------------------------------------------------- 4 通道
try:
    if srv is None:
        raise RuntimeError("server 未构建")
    import profiles
    built = []
    for spec in CH_SPECS:
        cfg = srv.default_channel(index=spec["index"])
        cfg["stream"] = spec["stream"]
        cfg["name"] = "验证通道 %d" % spec["index"]
        # 只保留组播 + 单播，减少无关子进程开销，确保两路都真实出流
        cfg["outputs"] = ["multicast", "unicast"]
        cfg["group"] = spec["group"]
        cfg["port"] = spec["mport"]
        cfg["unicast"] = spec["unicast"]
        cfg["iface"] = iface
        cfg["ffmpeg"] = ffmpeg
        cfg["source"] = "test"
        # 基础参数保证测试源可编码
        cfg["width"], cfg["height"] = 320, 180
        cfg["fps"], cfg["vbitrate"] = 15, 500
        ok_add, err = srv.add_channel(cfg)
        built.append((spec["stream"], ok_add, err))
    ok = all(x[1] for x in built) and len(srv.channels) == 2
    check("[通道] 建立 2 个通道(outputs 含 multicast+unicast, 地址互不冲突)", ok,
          "%s" % built)
except Exception as e:
    check("[通道] 建立 2 个通道", False, repr(e))

# ---------------------------------------------------------------- 5 绑定
bound_keys = []
try:
    if srv is None or not sid_test:
        raise RuntimeError("server 或 test 来源未就绪")
    for spec in CH_SPECS:
        key = "live/%s" % spec["stream"]
        srv.matrix.bind(sid_test, key, "primary")
        bound_keys.append(key)
    # 校验写回 cfg 的 active_source
    active = [(k, (srv.channel_by_key(k).cfg.get("active_source") if srv.channel_by_key(k) else None))
              for k in bound_keys]
    ok = all(a == sid_test for _, a in active)
    check("[绑定] test 来源绑定到两个通道并写回 active_source", ok, "%s" % active)
except Exception as e:
    check("[绑定] 来源绑定到通道", False, repr(e))

# ---------------------------------------------------------------- 6 收包 socket 准备
try:
    for spec in CH_SPECS:
        socks.append(("组播 ch%d" % spec["index"],
                      make_mcast_rx(spec["group"], spec["mport"], iface)))
        socks.append(("单播 ch%d" % spec["index"],
                      make_unicast_rx(spec["uport"])))
    check("[收包准备] 2 组播 + 2 单播 UDP socket 就绪", len(socks) == 4,
          "%s" % [x[0] for x in socks])
except Exception as e:
    check("[收包准备] UDP socket 就绪", False, repr(e))

# ---------------------------------------------------------------- 7~10 启动 / 收包 / 统计
if not ffmpeg:
    skip("[启动/收包/统计] ffmpeg 不可用，真实出流验证跳过", "未探测到 ffmpeg")
else:
    # 7 启动
    started = False
    try:
        srv.start_all()
        time.sleep(WAIT_START)
        channel_pids = [ch.proc.pid for ch in srv.channels
                        if ch.proc is not None and ch.proc.poll() is None]
        started = len(channel_pids) >= 1
        check("[启动] start_all() 后编码子进程存活", started,
              "存活 pid=%s, states=%s" % (
                  channel_pids,
                  [ch.state for ch in srv.channels]))
    except Exception as e:
        check("[启动] start_all()", False, repr(e))

    # 8 组播验证
    try:
        if not started:
            skip("[组播验证] 编码未启动", "无子进程")
        else:
            for (label, s) in socks:
                if not label.startswith("组播"):
                    continue
                ok, pkts, total, first, detail = recv_verify(s, label)
                check("[组播验证] %s 收到 TS 包(0x47)" % label, ok,
                      "包数=%d 字节=%d %s" % (pkts, total, detail))
    except Exception as e:
        check("[组播验证]", False, repr(e))

    # 9 单播验证
    try:
        if not started:
            skip("[单播验证] 编码未启动", "无子进程")
        else:
            for (label, s) in socks:
                if not label.startswith("单播"):
                    continue
                ok, pkts, total, first, detail = recv_verify(s, label)
                check("[单播验证] %s 收到 TS 包(0x47)" % label, ok,
                      "包数=%d 字节=%d %s" % (pkts, total, detail))
    except Exception as e:
        check("[单播验证]", False, repr(e))

    # 10 统计
    try:
        dash = srv.dashboard()
        stat = srv.statistic()
        streams = stat.get("streams", 0)
        check("[统计] dashboard()/statistic() 可调用且 streams>=2", streams >= 2,
              "statistic=%s" % dict(stat))
        print("       [信息] dashboard: streams=%d running=%d 组播=%d 单播=%d" % (
              len(dash.get("streams", [])),
              sum(1 for s in dash.get("streams", []) if s.get("running")),
              dash.get("protocols", {}).get("组播", 0),
              dash.get("protocols", {}).get("单播", 0)) if isinstance(dash.get("protocols"), dict)
              else "       [信息] dashboard: keys=%s" % list(dash.keys()))
    except Exception as e:
        check("[统计] dashboard()/statistic()", False, repr(e))

# ---------------------------------------------------------------- 11 清理
try:
    if srv is not None:
        srv.stop_all()
    for _label, s in socks:
        try:
            s.close()
        except Exception:
            pass
    # 确认编码子进程已退出
    alive = []
    for ch in (srv.channels if srv else []):
        if ch.proc is not None and ch.proc.poll() is None:
            alive.append(ch.proc.pid)
    check("[清理] stop_all() + socket 关闭 + 无残留编码子进程", not alive,
          "残留 pid=%s" % alive)
except Exception as e:
    check("[清理]", False, repr(e))

# ---------------------------------------------------------------- 日志证据
print("-" * 72)
print("运行日志（最后 25 条，节选）:")
for line in logs[-25:]:
    print("   " + str(line))

# ---------------------------------------------------------------- 12 总结
dt = time.time() - T0
print("=" * 72)
print("总结: PASS=%d  FAIL=%d  SKIP=%d  用时=%.1fs" % (PASS, FAIL, SKIP, dt))
verdict = "PASS" if (FAIL == 0 and PASS > 0) else ("SKIP" if (PASS == 0 and SKIP > 0 and FAIL == 0) else "FAIL")
print("整体结论: %s" % verdict)
print("=" * 72)
sys.exit(0 if FAIL == 0 else 1)
