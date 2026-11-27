#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
lan_discovery.py —— AI-VOX3 局域网自动发现（v7.6）

一条极轻量的 UDP 协议，让「接收端」在局域网里自动找到「流媒体服务器」，
并把组播地址 / 端口 / 单播地址 / HTTP 拉流地址自动填入，不需要手工抄 IP。

协议（JSON over UDP，单包 < 1400 字节）：
  组播组   239.255.43.199   端口 45320（与业务流端口完全隔离）
  probe    {"magic":"AIVOX3-DISC/1","type":"probe","reply_port":45320,...}
  announce {"magic":"AIVOX3-DISC/1","type":"announce","server_id":...,"channels":[...]}
  bye      {"magic":"AIVOX3-DISC/1","type":"bye","server_id":...}

三种发现途径互为兜底，任一可用即可：
  1. 组播：服务端每 3 秒组播 announce，客户端加入组播组被动收听；
  2. 单播/广播 probe：客户端向 255.255.255.255、各网卡网段广播及指定 IP
     发 probe，服务端单播回复（跨 VLAN 组播被阻断时仍能发现）；
  3. HTTP 兜底：客户端对已知 IP 请求 /index/api/getLanDiscovery 取同一份数据。

纯标准库，无第三方依赖。
"""
import json
import os
import socket
import struct
import threading
import time
import urllib.request
import uuid

MAGIC = "AIVOX3-DISC/1"
DISCOVERY_GROUP = "239.255.43.199"
DISCOVERY_PORT = 45320
ANNOUNCE_INTERVAL = 3.0
PEER_TTL = 15.0
SOCKET_TIMEOUT = 0.4

# 本机唯一标识（重装系统/换机器会变，仅用于去重，不作为安全凭据）
try:
    _SID = str(uuid.getnode())
except Exception:
    _SID = "aivox3"


def local_ips():
    """列出本机所有 IPv4（不含回环），失败时退化为 UDP connect 探测。"""
    out = []
    try:
        for v in socket.gethostbyname_ex(socket.gethostname())[2]:
            if v and v.count(".") == 3 and not v.startswith("127."):
                out.append(v)
    except Exception:
        pass
    if not out:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("223.5.5.5", 53))
            out.append(s.getsockname()[0])
            s.close()
        except Exception:
            pass
    return sorted(set(out)) or ["127.0.0.1"]


def primary_ip():
    ips = [x for x in local_ips() if x != "127.0.0.1"]
    return ips[0] if ips else "127.0.0.1"


def broadcast_targets():
    """组播 + 受限广播 + 各网卡 /24、/16 网段广播 + 本机回环。"""
    t = [DISCOVERY_GROUP, "255.255.255.255", "127.0.0.1"]
    for ip in local_ips():
        p = ip.split(".")
        if len(p) == 4:
            t.append("%s.%s.%s.255" % (p[0], p[1], p[2]))
            t.append("%s.%s.255.255" % (p[0], p[1]))
    return sorted(set(t))


def _new_socket(port=DISCOVERY_PORT, bind_any=True):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    except Exception:
        pass
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 256 << 10)
    except Exception:
        pass
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, struct.pack("B", 2))
    except Exception:
        pass
    if bind_any:
        s.bind(("", port))
    # 在 Windows 上用 INADDR_ANY 加入组播经常收不到包，逐个本机网卡重试
    grp = socket.inet_aton(DISCOVERY_GROUP)
    for iface in ["0.0.0.0"] + local_ips():
        try:
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                         struct.pack("4s4s", grp, socket.inet_aton(iface)))
        except Exception:
            pass
    s.settimeout(SOCKET_TIMEOUT)
    return s


def _pack(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _unpack(raw):
    try:
        d = json.loads(raw.decode("utf-8"))
        return d if isinstance(d, dict) and d.get("magic") == MAGIC else None
    except Exception:
        return None


def _chan_view(ch, ip, http_port):
    """把一条 MediaChannel 压成接收端能直接用的地址清单。"""
    c = ch.cfg
    app = c.get("app", "live")
    stream = c.get("stream", "?")
    outs = c.get("outputs", []) or []
    group = c.get("group", "239.255.43.100")
    port = int(c.get("port", 6000) or 6000)
    uni = str(c.get("unicast", "") or "").split(",")[0].strip()
    if not uni:
        uni = "127.0.0.1:%d" % (port + 1)
    return {
        "key": "%s/%s" % (app, stream),
        "app": app, "stream": stream,
        "name": c.get("name") or ("通道 %s" % stream),
        "running": bool(ch.is_running()) if hasattr(ch, "is_running") else False,
        "outputs": list(outs),
        "group": group, "port": port,
        "unicast": uni,
        "http_flv": "http://%s:%d/%s/%s.flv" % (ip, http_port, app, stream),
        "http_ts": "http://%s:%d/%s/%s.ts" % (ip, http_port, app, stream),
        "hls": "http://%s:%d/%s/%s/index.m3u8" % (ip, http_port, app, stream),
    }


def build_payload(server, peers=None):
    """服务端通告内容；同时是 /index/api/getLanDiscovery 的返回值。"""
    try:
        ip = server.http_ip()
    except Exception:
        ip = primary_ip()
    try:
        port = int(server.http_port)
    except Exception:
        port = 8080
    chans = []
    try:
        for ch in list(server.channels):
            chans.append(_chan_view(ch, ip, port))
    except Exception:
        pass
    return {
        "magic": MAGIC, "type": "announce",
        "server_id": _SID + ":%d" % port,
        "name": "AI-VOX3 MediaServer",
        "version": "7.6",
        "ip": ip, "http_port": port,
        "host": socket.gethostname(),
        "timestamp": time.time(),
        "channel_count": len(chans),
        "channels": chans,
        "peers": list(peers or []),
        "multicast_group": DISCOVERY_GROUP,
        "discovery_port": DISCOVERY_PORT,
    }


# ============================================================================ 服务端：被动应答 + 周期通告
class DiscoveryService:
    """随 MediaServer.start_http() 一起启动；关闭 HTTP 时一起停止。"""

    def __init__(self, server, on_log=None, group=DISCOVERY_GROUP, port=DISCOVERY_PORT):
        self.server = server
        self.group = group
        self.port = port
        self.on_log = on_log or (lambda s: None)
        self.stop_evt = threading.Event()
        self.sock = None
        self.threads = []
        self.peers = {}           # sid -> {"payload":..., "last":ts}
        self.lock = threading.RLock()
        self.sent = 0
        self.answered = 0

    def log(self, s):
        try:
            self.on_log("[发现] " + s)
        except Exception:
            pass

    def payload(self):
        with self.lock:
            now = time.time()
            live = [dict(v["payload"], last_seen=round(now - v["last"], 1))
                    for v in self.peers.values() if now - v["last"] < PEER_TTL]
        return build_payload(self.server, live)

    def start(self):
        if self.sock:
            return True
        try:
            self.sock = _new_socket(self.port)
        except Exception as e:
            self.log("启动失败（端口 %d 被占用？）: %s" % (self.port, e))
            self.sock = None
            return False
        self.stop_evt.clear()
        for fn in (self._recv_loop, self._announce_loop):
            t = threading.Thread(target=fn, daemon=True, name="aivox3-disc-" + fn.__name__)
            t.start()
            self.threads.append(t)
        self.log("局域网发现已开启：组播 %s:%d / 广播单播探测 / HTTP 兜底" %
                 (self.group, self.port))
        self._announce()
        return True

    def _announce(self):
        if not self.sock:
            return
        try:
            data = _pack(self.payload())
            self.sock.sendto(data, (self.group, self.port))
            for ip in local_ips():
                try:
                    self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                                         socket.inet_aton(ip))
                except Exception:
                    pass
                try:
                    self.sock.sendto(data, (self.group, self.port))
                except Exception:
                    pass
            self.sent += 1
        except Exception:
            pass

    def _reply(self, addr, reply_port=0):
        if not self.sock:
            return
        try:
            data = _pack(self.payload())
            self.sock.sendto(data, (addr[0], int(reply_port or addr[1] or self.port)))
            self.answered += 1
        except Exception:
            pass

    def _recv_loop(self):
        while not self.stop_evt.is_set() and self.sock:
            try:
                raw, addr = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            msg = _unpack(raw)
            if not msg:
                continue
            sid = msg.get("server_id", "")
            mine = "%s:%s" % (_SID, getattr(self.server, "http_port", self.port))
            if msg.get("type") == "probe":
                self._reply(addr, msg.get("reply_port", 0))
            elif msg.get("type") == "announce" and sid and sid != mine:
                with self.lock:
                    self.peers[sid] = {"payload": {k: msg.get(k) for k in
                                                   ("server_id", "name", "ip", "http_port",
                                                    "host", "channel_count")},
                                       "last": time.time()}
            elif msg.get("type") == "bye":
                with self.lock:
                    self.peers.pop(sid, None)

    def _announce_loop(self):
        while not self.stop_evt.wait(ANNOUNCE_INTERVAL):
            self._announce()

    def stop(self):
        self.stop_evt.set()
        if self.sock:
            try:
                _p = _pack({"magic": MAGIC, "type": "bye",
                            "server_id": "%s:%s" % (_SID, getattr(self.server, "http_port", self.port))})
                self.sock.sendto(_p, (self.group, self.port))
            except Exception:
                pass
            try:
                self.sock.close()
            except Exception:
                pass
        self.sock = None
        self.log("局域网发现已停止")


# ============================================================================ 接收端：主动探测 + 被动收听
class DiscoveryClient:
    """后台线程持续发现；GUI 通过 snapshot() 拿列表，通过 on_change 收到刷新通知。"""

    def __init__(self, on_change=None, on_log=None, port=DISCOVERY_PORT):
        self.port = port
        self.on_change = on_change or (lambda: None)
        self.on_log = on_log or (lambda s: None)
        self.servers = {}         # sid -> {"payload":..., "last":ts, "via":...}
        self.sigs = {}            # sid -> 内容签名（内容没变就不打扰 UI，省 CPU）
        self.lock = threading.RLock()
        self.stop_evt = threading.Event()
        self.sock = None
        self.threads = []
        self.errors = []

    def log(self, s):
        try:
            self.on_log("[发现] " + s)
        except Exception:
            pass

    def start(self):
        if self.sock:
            return True
        try:
            self.sock = _new_socket(self.port)
        except Exception as e:
            self.errors.append(str(e))
            self.log("监听失败: " + str(e))
            self.sock = None
            return False
        self.stop_evt.clear()
        for fn in (self._recv_loop, self._probe_loop, self._expire_loop):
            t = threading.Thread(target=fn, daemon=True, name="aivox3-disc-cli-" + fn.__name__)
            t.start()
            self.threads.append(t)
        self.probe()
        return True

    def _probe_packet(self):
        return _pack({"magic": MAGIC, "type": "probe",
                      "client_id": str(uuid.uuid4())[:8],
                      "reply_port": self.port})

    def probe(self, target=None, port=None):
        """target=None → 组播/广播/回环全发；给 IP 则只做定向单播探测。
        port 可覆盖目标端口（跨端口测试 / 服务端自定义发现端口时使用）。"""
        if not self.sock:
            return 0
        pkt = self._probe_packet()
        dest_port = int(port or self.port)
        targets = [target] if target else broadcast_targets()
        n = 0
        for t in targets:
            try:
                self.sock.sendto(pkt, (t, dest_port))
                n += 1
            except Exception:
                pass
        return n

    def http_probe(self, ip, port, timeout=1.5):
        """跨网段 / 组播被禁时的兜底：直接 GET 服务端的地址簿。"""
        url = "http://%s:%s/index/api/getLanDiscovery" % (ip, port)
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                j = json.loads(r.read().decode("utf-8"))
            if j.get("code") == 0 and isinstance(j.get("data"), dict):
                self._merge(j["data"], "HTTP")
                self.log("HTTP 探测成功 %s:%s（%s 个通道）" %
                         (ip, port, j["data"].get("channel_count", 0)))
                return True
        except Exception as e:
            self.errors.append("HTTP %s: %s" % (url, e))
        return False

    @staticmethod
    def _sig(msg):
        """忽略 timestamp / last_seen 等内容无关字段，只比较真正的地址信息。"""
        keys = ("server_id", "name", "ip", "http_port", "host",
                "channel_count", "channels", "peers")
        return json.dumps([msg.get(k) for k in keys], ensure_ascii=False,
                          sort_keys=True, default=str)

    def _merge(self, msg, via):
        sid = msg.get("server_id") or ("%s:%s" % (msg.get("ip"), msg.get("http_port")))
        sig = self._sig(msg)
        with self.lock:
            changed = self.sigs.get(sid) != sig
            self.sigs[sid] = sig
            self.servers[sid] = {"payload": msg, "last": time.time(), "via": via}
        # 每 3 秒一次的周期通告若内容完全相同，不触发 GUI 重绘（降低整机占用）
        if changed:
            try:
                self.on_change()
            except Exception:
                pass
        return sid

    def _recv_loop(self):
        while not self.stop_evt.is_set() and self.sock:
            try:
                raw, addr = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            msg = _unpack(raw)
            if not msg or msg.get("type") not in ("announce", "bye"):
                continue
            if msg.get("type") == "bye":
                with self.lock:
                    self.servers.pop(msg.get("server_id", ""), None)
                try:
                    self.on_change()
                except Exception:
                    pass
                continue
            self._merge(dict(msg, ip=msg.get("ip") or addr[0]),
                        "组播" if addr[0] != msg.get("ip") else "单播应答")

    def _probe_loop(self):
        # 前 30 秒每 5 秒探一次，之后每 12 秒一次（后台占用极低）
        first = time.time()
        while not self.stop_evt.wait(5.0 if time.time() - first < 30 else 12.0):
            self.probe()

    def _expire_loop(self):
        while not self.stop_evt.wait(4.0):
            now = time.time()
            changed = False
            with self.lock:
                for k in list(self.servers):
                    if now - self.servers[k]["last"] > PEER_TTL:
                        self.servers.pop(k, None)
                        changed = True
            if changed:
                try:
                    self.on_change()
                except Exception:
                    pass

    def snapshot(self, include_stale=False):
        now = time.time()
        with self.lock:
            out = []
            for sid, v in self.servers.items():
                age = now - v["last"]
                if not include_stale and age > PEER_TTL:
                    continue
                d = dict(v["payload"])
                d["last_seen"] = round(age, 1)
                d["via"] = v["via"]
                d["online"] = age <= PEER_TTL
                out.append(d)
        return sorted(out, key=lambda x: (x.get("ip", ""), x.get("http_port", 0)))

    def all_channels(self):
        """展平成 (server, channel) 列表，供「地址自动填入」下拉使用。"""
        rows = []
        for s in self.snapshot():
            for c in (s.get("channels") or []):
                rows.append((s, c))
        return rows

    def stop(self):
        self.stop_evt.set()
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
        self.sock = None


def apply_to_config(server, channel, base=None):
    """把发现到的 (服务器, 通道) 转成接收端配置字典 —— 地址自动填入的唯一入口。"""
    c = dict(base or {})
    ip = server.get("ip") or primary_ip()
    port = int(channel.get("port") or 6000)
    uni = str(channel.get("unicast") or ("%s:%d" % (ip, port + 1)))
    # 单播目标可能是「对端IP:端口」；接收端要绑本机，故只取端口，IP 用 0.0.0.0
    uport = uni.rsplit(":", 1)[-1] if ":" in uni else str(port + 1)
    c.update({
        "group": channel.get("group") or "239.255.43.100",
        "port": port,
        "unicast": "0.0.0.0:" + uport,
        "iface": primary_ip(),
        "server_ip": ip,
        "server_http_port": int(server.get("http_port") or 8090),
        "server_key": server.get("server_id", ""),
        "channel_key": channel.get("key", ""),
        "http_flv": channel.get("http_flv", ""),
        "http_ts": channel.get("http_ts", ""),
        "hls": channel.get("hls", ""),
        "auto_filled": True,
    })
    outputs = channel.get("outputs") or []
    if "multicast" in outputs and "unicast" not in outputs:
        c["mode"] = "multicast"
    elif "unicast" in outputs and "multicast" not in outputs:
        c["mode"] = "unicast"
    else:
        c["mode"] = "both"
    return c
