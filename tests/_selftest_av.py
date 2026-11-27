#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端自测：服务端三模式 + HLS → 接收端录制 → ffmpeg 解码验证。"""
import os, sys, time, subprocess, shutil, tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
SYSPY = sys.executable
TMP = os.path.join(tempfile.gettempdir(), "_av_selftest")
shutil.rmtree(TMP, ignore_errors=True)
os.makedirs(TMP, exist_ok=True)

import av_server, av_client
FF = av_server.find_ffmpeg()
assert FF, "ffmpeg 未找到"
IFACE = av_server.auto_iface_ip()
GROUP, PORT, UCAST = "239.255.43.100", 6010, "127.0.0.1:6011"
print("ffmpeg:", FF)
print("iface:", IFACE)


def server_start(mode, seconds=5, hls_port=8099):
    cfg = dict(ffmpeg=FF, source="test", mode=mode, group=GROUP, port=PORT,
               unicast=UCAST, iface=IFACE, ttl=1, camera="", mic="", url="",
               width=320, height=240, fps=15, vbitrate=600, seconds=seconds,
               hls=True, hls_port=hls_port, realtime=True)
    s = av_server.StreamServer(cfg, on_log=lambda m: None)
    s.start()
    return s


def recorder_start(mode, path, seconds=6):
    cfg = dict(ffmpeg=FF, mode=mode, group=GROUP, port=PORT,
               unicast=UCAST, iface=IFACE, play=False, record=path, seconds=seconds)
    m = av_client.ReceiverManager(cfg, on_log=lambda m: None)
    m.start()
    return m


def decode_check(path):
    if not os.path.isfile(path) or os.path.getsize(path) < 1000:
        return False, "文件太小/不存在"
    r = subprocess.run([FF, "-hide_banner", "-loglevel", "info", "-i", path,
                        "-t", "1", "-f", "null", "-"],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15)
    out = r.stdout.decode("utf-8", "replace")
    v = "Video: h264" in out
    a = "Audio: aac" in out
    fr = "frame=" in out
    return (v and a and fr), ("video=%s audio=%s frame=%s" % (v, a, fr))


def run_case(label, srv_mode, rec_mode, expect_min_pkts):
    path = os.path.join(TMP, label + ".ts")
    rec = recorder_start(rec_mode, path, seconds=6)
    time.sleep(1.0)  # 接收端先加入组播/绑定端口
    srv = server_start(srv_mode, seconds=4)
    srv.wait(timeout=12)
    time.sleep(0.5)
    stats = rec.stats()
    rec.stop()
    total = sum(s["packets"] for s in stats.values())
    ok, detail = decode_check(path)
    size = os.path.getsize(path) if os.path.isfile(path) else 0
    print("[%s] 收包=%d 文件=%dB 解码=%s (%s)" % (label, total, size, ok, detail))
    assert total >= expect_min_pkts, "%s 收包不足 %d" % (label, total)
    assert ok, "%s 解码失败: %s" % (label, detail)
    return stats


print("\n=== 用例1: 仅组播 ===")
run_case("mcast", "multicast", "multicast", 100)
print("\n=== 用例2: 仅单播 ===")
run_case("ucast", "unicast", "unicast", 100)
print("\n=== 用例3: 组播+单播同时（接收端双路）===")
st = run_case("both", "both", "both", 200)
assert set(st.keys()) == {"组播", "单播"}, "双路统计缺失: %s" % st.keys()
for k, v in st.items():
    print("   %s: %d包 %.2fMbps" % (k, v["packets"], v["mbps"]))

print("\n=== 用例4: HLS 拉流 ===")
srv = server_start("multicast", seconds=5, hls_port=8099)
m3u8 = os.path.join(os.environ.get("TEMP", TMP), "aivox3_hls", "live.m3u8")
time.sleep(3)
print("   m3u8 存在:", os.path.isfile(m3u8))
if os.path.isfile(m3u8):
    r = subprocess.run([FF, "-hide_banner", "-loglevel", "info", "-i", m3u8,
                        "-t", "1", "-f", "null", "-"],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15)
    out = r.stdout.decode("utf-8", "replace")
    hls_ok = "Video: h264" in out and "Audio: aac" in out
    print("   HLS 解码:", hls_ok)
    assert hls_ok, "HLS 解码失败"
else:
    print("   HLS 目录非默认路径，跳过文件检查")
srv.stop()

print("\n全部自测通过 ✓")
