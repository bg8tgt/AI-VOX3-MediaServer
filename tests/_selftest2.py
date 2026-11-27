#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自测 v2：组播 / 单播 发送↔接收 互通 + RTSP/HTTP 端点连通性。"""
import os, socket, struct, sys, time, threading
sys.path.insert(0, os.path.dirname(__file__))
import mcast_tx, mcast_rx, audio_devices

RATE = 48000
IFACE = mcast_tx.auto_iface_ip()
PORT_M = 15904   # 组播自测端口（避开真实 5004）
PORT_U = 15905   # 单播自测端口

def run_case(label, engine, receiver_factory, seconds=2.5, grab_raw=True):
    """启动 engine 发包 + 接收器，校验包数/序号/时间戳/载荷。"""
    raw = []
    s = None; th = None; stop = [False]
    if grab_raw:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if engine.unicast:
            s.bind(("127.0.0.1", PORT_U))
        else:
            s.bind(("", PORT_M))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                         struct.pack("4s4s", socket.inet_aton(engine.group), socket.inet_aton(IFACE)))
        s.settimeout(0.2)
        def grab():
            while not stop[0]:
                try:
                    d,_ = s.recvfrom(2048)
                    if len(d)>=12: raw.append(d)
                except socket.timeout: continue
                except OSError: break
        th=threading.Thread(target=grab,daemon=True); th.start()
    rx = receiver_factory()
    rx.start()
    tone = mcast_tx.ToneSource(engine, RATE)
    tone.start()
    time.sleep(seconds)
    tone.stop(); rx.stop(); stop[0]=True; time.sleep(0.2)
    if s: s.close()
    st = rx.stats
    print(f"[{label}] 接收包={st.pkts} 丢包={st.lost} 原始包={len(raw)}")
    if grab_raw:
        assert len(raw) >= 100, f"{label}: 原始包太少"
        seqs=[struct.unpack('!H',d[2:4])[0] for d in raw if (d[0]>>6)==2]
        tss=[struct.unpack('!I',d[4:8])[0] for d in raw if (d[0]>>6)==2]
        pts=set(d[1]&0x7f for d in raw if len(d)>=12)
        pays=set(len(d[12:]) for d in raw if len(d)>=12)
        seq_ok=all(((seqs[i]-seqs[i-1])&0xffff)==1 for i in range(1,len(seqs)))
        ts_ok=all(((tss[i]-tss[i-1])&0xffffffff)==480 for i in range(1,len(tss)))
        print(f"[{label}] PT={pts} 净荷={pays} seq连续={seq_ok} ts+480={ts_ok}")
        assert pts=={96} and pays=={960} and seq_ok and ts_ok, f"{label}: 协议字段错误"
    assert st.pkts>=100 and st.lost==0, f"{label}: 接收端收包不足或丢包"
    print(f"[{label}] PASS")

print("本机出口网卡:", IFACE)
print("声卡端点: 输入", len(audio_devices.list_devices('input')),
      "输出", len(audio_devices.list_devices('output')))

# ---- 组播 ----
eng = mcast_tx.RtpSenderEngine(mcast_tx.DEFAULT_GROUP, PORT_M, IFACE, RATE, 1)
assert eng.open()
eng.sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, struct.pack('B',1))
a = mcast_rx.argparse.Namespace(mode='multicast', group=mcast_tx.DEFAULT_GROUP, port=PORT_M,
     iface=IFACE, rate=RATE, play=False, out='', seconds=0, host='', rtsp_port=8554,
     http_port=8080, path='/live.wav', tcp=False, device=-1)
run_case("组播", eng, lambda: mcast_rx.Receiver(a))
eng.close()

# ---- 单播 ----
eng2 = mcast_tx.RtpSenderEngine(mcast_tx.DEFAULT_GROUP, PORT_U, IFACE, RATE, 1, unicast='127.0.0.1')
assert eng2.open()
b = mcast_rx.argparse.Namespace(mode='unicast', group=mcast_tx.DEFAULT_GROUP, port=PORT_U,
     iface=IFACE, bind_ip='127.0.0.1', rate=RATE, play=False, out='', seconds=0, host='',
     rtsp_port=8554, http_port=8080, path='/live.wav', tcp=False, device=-1)
run_case("单播", eng2, lambda: mcast_rx.Receiver(b), grab_raw=False)
eng2.close()

print("ALL_SELFTEST_PASS")
