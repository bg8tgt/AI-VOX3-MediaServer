#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自测：本发送端 <-> 现有 mcast_receiver.McastReceiver，验证协议互通。
仅测试用，不进交付包。"""
import os
import socket
import struct
import sys
import time
import math

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, r"E:\ESP32\兑换的S3\dev\pc")

import mcast_tx
from mcast_receiver import McastReceiver

GROUP = "239.255.42.99"
PORT = 5004
RATE = 48000
IFACE = mcast_tx.auto_iface_ip()
print("本机出口网卡:", IFACE)

# 发送引擎（测试用：把组播回环打开，否则本机接收端收不到）
eng = mcast_tx.RtpSenderEngine(GROUP, PORT, IFACE, RATE, 1, 100.0)
assert eng.open(), "发送引擎打开失败"
eng.sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, struct.pack("B", 1))

# 抓原始 UDP 包，校验 RTP 头/载荷
raw = []
sraw = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
sraw.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
sraw.bind(("", PORT))
sraw.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                struct.pack("4s4s", socket.inet_aton(GROUP), socket.inet_aton(IFACE)))
sraw.settimeout(0.3)

pcm_chunks = []
rx = McastReceiver(group=GROUP, port=PORT, iface=IFACE, rate=RATE,
                   on_pcm=lambda b: pcm_chunks.append(b))
assert rx.start(), "接收器启动失败"

tone = mcast_tx.ToneSource(eng, RATE)
tone.start()

# 同时抓原始包（另起线程）
raw_stop = [False]
def raw_loop():
    while not raw_stop[0]:
        try:
            d, _ = sraw.recvfrom(2048)
            if len(d) >= 12:
                raw.append(d)
        except socket.timeout:
            continue
import threading
th = threading.Thread(target=raw_loop, daemon=True)
th.start()

time.sleep(3.0)
tone.stop()
rx.stop()
raw_stop[0] = True
time.sleep(0.2)
eng.close()

print(f"接收包数(McastReceiver)= {rx.pkts}, 丢包={rx.lost}, 乱序={rx.ooo}, 码率={rx.kbps:.0f}kbps")

# ---- 校验原始 RTP ----
assert len(raw) >= 50, f"原始包太少: {len(raw)}"
seqs, tss, pts, pays = [], [], [], []
for d in raw:
    if len(d) < 12 or (d[0] >> 6) != 2:
        continue
    pts.append(d[1] & 0x7F)
    seqs.append(struct.unpack("!H", d[2:4])[0])
    tss.append(struct.unpack("!I", d[4:8])[0])
    pays.append(d[12:])
assert all(p == 96 for p in pts), f"PT 非 96: {set(pts)}"
assert all(len(p) == 960 for p in pays), f"净荷非 960B: {set(len(p) for p in pays)}"
# 按发送顺序（用 raw 到达顺序）校验 seq 步进 1、ts 步进 480
seq_ok = all(((seqs[i] - seqs[i-1]) & 0xFFFF) == 1 for i in range(1, len(seqs)))
ts_ok = all(((tss[i] - tss[i-1]) & 0xFFFFFFFF) == 480 for i in range(1, len(tss)))
print(f"原始包={len(raw)} PT=96 净荷=960B seq连续={seq_ok} ts+480={ts_ok}")

# ---- 校验载荷字节序 & 频率 ----
# 取一包 payload（大端 L16），解码后应满足 1kHz 正弦
p = pays[0]
samples = list(struct.unpack("!480h", p))
# 过零点计数估算频率：1kHz @48k => 每 48 样本一个周期
zc = 0
for i in range(1, len(samples)):
    if samples[i-1] < 0 <= samples[i]:
        zc += 1
freq_est = zc * 48000.0 / len(samples)
peak = max(abs(v) for v in samples)
print(f"载荷解码: 过零={zc} 估计频率={freq_est:.0f}Hz 峰值={peak}({-6.0:.1f}dBFS 目标≈16383)")

assert seq_ok, "序号不连续"
assert ts_ok, "时间戳步进不对"
assert 900 <= freq_est <= 1100, f"频率不对: {freq_est}"
assert 15000 <= peak <= 18000, f"峰值不对: {peak}"
assert rx.lost == 0, f"接收端丢包: {rx.lost}"
print("SELFTEST_PASS")
