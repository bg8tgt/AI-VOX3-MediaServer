#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI-VOX3 组播/单播接收端（Windows）—— 统一客户端，纯标准库
=====================================================================================
接收 ESP32 音频网关的流，三种模式任选：

  1) 组播 RTP   udp://239.255.42.99:5004      PT=96 L16 BE 单声道 48k，10ms/包
  2) RTSP 单播  rtsp://<设备IP>:8554/live     OPTIONS→DESCRIBE→SETUP→PLAY
                - UDP 单播：客户端 client_port，设备发到该端口
                - TCP 交错：RTP 塞在 RTSP 连接的 $ 通道里（VLC/PotPlayer 默认）
  3) HTTP 流    http://<设备IP>:8080/live.wav  44B WAV 头 + 裸 PCM s16le 立体声 48k
                /live.mp3（MP3 码流，存文件交给系统播放器）/live.raw

三种模式都支持：实时播放（waveOut）、存 WAV、丢包/抖动/码率/电平统计。
音频输出设备用 audio_devices 全量枚举（含 USB 声卡/立体声混音，离线标注）。

用法：
  python mcast_rx.py                                    # GUI
  python mcast_rx.py --list-devices                     # 列出输出设备
  python mcast_rx.py --nogui --mode multicast --seconds 10 --play -o out.wav
  python mcast_rx.py --nogui --mode rtsp --host 172.16.1.78 --seconds 10 --play
  python mcast_rx.py --nogui --mode http --host 172.16.1.78 --path /live.wav -o a.wav
"""
import argparse
import ctypes
import math
import os
import queue
import socket
import struct
import sys
import threading
import time
import wave

try:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import audio_devices as ad

DEFAULT_GROUP = "239.255.42.99"
DEFAULT_PORT = 5004
DEFAULT_RATE = 48000
RTP_PT = 96


# ============================================================================= waveOut 播放
class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [("wFormatTag", ctypes.c_ushort), ("nChannels", ctypes.c_ushort),
                ("nSamplesPerSec", ctypes.c_uint), ("nAvgBytesPerSec", ctypes.c_uint),
                ("nBlockAlign", ctypes.c_ushort), ("wBitsPerSample", ctypes.c_ushort),
                ("cbSize", ctypes.c_ushort)]


class WAVEHDR(ctypes.Structure):
    _fields_ = [("lpData", ctypes.c_char_p), ("dwBufferLength", ctypes.c_uint),
                ("dwBytesRecorded", ctypes.c_uint), ("dwUser", ctypes.c_void_p),
                ("dwFlags", ctypes.c_uint), ("dwLoops", ctypes.c_uint),
                ("lpNext", ctypes.c_void_p), ("reserved", ctypes.c_void_p)]


WHDR_DONE = 0x00000001


class WavePlayer:
    """waveOut 播放（轮询 WHDR_DONE，与固件客户端同款，避开回调 ABI 坑）。"""
    def __init__(self, rate=DEFAULT_RATE, channels=1, bits=16, device=0,
                 buffers=24, ms_per_buffer=80):
        self.rate, self.ch, self.bits, self.device = rate, channels, bits, device
        self.h = ctypes.c_void_p()
        self.winmm = ctypes.windll.winmm
        self.buffers = buffers
        self.bufsize = int(rate * channels * bits // 8 * ms_per_buffer / 1000)
        self.bufsize -= self.bufsize % (channels * bits // 8) or 1
        self._hdr, self._buf = [], []
        self.underruns = 0
        self.written = 0
        self.ok = False
        self.recoveries = 0
        self.last_err = 0
        w = self.winmm
        w.waveOutOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint,
                                  ctypes.POINTER(WAVEFORMATEX), ctypes.c_void_p,
                                  ctypes.c_void_p, ctypes.c_uint]
        w.waveOutOpen.restype = ctypes.c_uint
        w.waveOutPrepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), ctypes.c_uint]
        w.waveOutWrite.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), ctypes.c_uint]
        w.waveOutUnprepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), ctypes.c_uint]
        w.waveOutReset.argtypes = [ctypes.c_void_p]
        w.waveOutClose.argtypes = [ctypes.c_void_p]
        w.waveOutGetNumDevs.restype = ctypes.c_uint

    def open(self):
        fmt = WAVEFORMATEX(1, self.ch, self.rate,
                           self.rate * self.ch * self.bits // 8,
                           self.ch * self.bits // 8, self.bits, 0)
        dev = self.device if self.device is not None and self.device >= 0 else -1
        r = self.winmm.waveOutOpen(ctypes.byref(self.h), ctypes.c_uint(dev),
                                   ctypes.byref(fmt), None, None, 0)
        if r != 0:
            print(f"[播放] waveOutOpen 失败 code={r} 设备={dev}")
            return False
        for _ in range(self.buffers):
            b = ctypes.create_string_buffer(self.bufsize)
            hdr = WAVEHDR(lpData=ctypes.cast(b, ctypes.c_char_p), dwBufferLength=0,
                          dwBytesRecorded=0, dwUser=None, dwFlags=WHDR_DONE,
                          dwLoops=0, lpNext=None, reserved=None)
            prc = self.winmm.waveOutPrepareHeader(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
            if prc != 0:
                print("prepareHeader rc=", prc)
            self._buf.append(b)
            self._hdr.append(hdr)
        self.ok = True
        return True

    def _wait_free(self, timeout=1.5):
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < timeout:
            for i, hdr in enumerate(self._hdr):
                if hdr.dwBufferLength == 0 or (hdr.dwFlags & WHDR_DONE):
                    return i
            time.sleep(0.004)
        return None

    def _recover(self):
        try:
            self.winmm.waveOutReset(self.h)
            for hdr in self._hdr:
                self.winmm.waveOutUnprepareHeader(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
                hdr.dwBufferLength = 0
                hdr.dwFlags = WHDR_DONE
                self.winmm.waveOutPrepareHeader(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
            self.recoveries += 1
        except Exception:
            pass

    def write(self, pcm):
        if not self.ok or not pcm:
            return
        off = 0
        while off < len(pcm):
            chunk = pcm[off:off + self.bufsize]
            off += len(chunk)
            idx = self._wait_free()
            if idx is None:
                self.underruns += 1
                self._recover()
                idx = self._wait_free(0.5)
                if idx is None:
                    return
            buf, hdr = self._buf[idx], self._hdr[idx]
            ctypes.memmove(buf, chunk, len(chunk))
            hdr.dwBufferLength = len(chunk)
            hdr.dwFlags &= ~WHDR_DONE  # 只能清 DONE，清 0 会掉 WHDR_PREPARED
            rc = self.winmm.waveOutWrite(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
            if rc != 0:
                self.last_err = rc
                self.underruns += 1
                return
            self.written += len(chunk)

    def close(self):
        if not self.ok:
            return
        self.ok = False
        try:
            self.winmm.waveOutReset(self.h)
            for hdr in self._hdr:
                self.winmm.waveOutUnprepareHeader(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
            self.winmm.waveOutClose(self.h)
        except Exception:
            pass


class PlaybackThread(threading.Thread):
    """播放必须与接收解耦：接收线程只 push（队满丢最旧），本线程喂声卡。"""
    def __init__(self, player, max_pkts=40):
        super().__init__(daemon=True)
        self.player = player
        self.q = queue.Queue(maxsize=max_pkts)
        self.drops = 0
        self.running = True

    def push(self, pcm):
        try:
            self.q.put_nowait(pcm)
        except queue.Full:
            try:
                self.q.get_nowait()
            except queue.Empty:
                pass
            self.drops += 1
            try:
                self.q.put_nowait(pcm)
            except queue.Full:
                pass

    def run(self):
        while self.running:
            try:
                pcm = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if pcm is None:
                break
            if self.player:
                self.player.write(pcm)

    def stop(self):
        self.running = False
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass


# ============================================================================= 统计
class Stats:
    def __init__(self):
        self.reset()

    def reset(self):
        self.pkts = 0
        self.lost = 0
        self.ooo = 0
        self.bytes = 0
        self.last_seq = None
        self.jit_sum = 0.0
        self.jit_n = 0
        self.prev_transit = None
        self.t0 = None
        self.ts0 = None
        self.peak = 0
        self.last_rx = 0.0

    def feed(self, seq, ts, payload_len, rate):
        now = time.perf_counter()
        if self.t0 is None:
            self.t0, self.ts0 = now, ts
        if self.last_seq is not None:
            d = (seq - self.last_seq) & 0xFFFF
            if 1 < d < 0x8000:
                self.lost += d - 1
            elif d == 0 or d > 0x8000:
                self.ooo += 1
        self.last_seq = seq
        self.pkts += 1
        self.bytes += payload_len
        transit = (now - self.t0) - (ts - self.ts0) / float(rate)
        if self.prev_transit is not None:
            self.jit_sum += abs(transit - self.prev_transit)
            self.jit_n += 1
        self.prev_transit = transit
        self.last_rx = now
        return now

    def feed_bytes(self, n):
        self.pkts += 1
        self.bytes += n
        self.last_rx = time.perf_counter()
        if self.t0 is None:
            self.t0 = self.last_rx

    def loss_pct(self):
        tot = self.pkts + self.lost
        return 100.0 * self.lost / tot if tot else 0.0

    def jitter_ms(self):
        return 1000.0 * self.jit_sum / self.jit_n if self.jit_n else 0.0

    def kbps(self):
        if not self.t0:
            return 0.0
        return self.bytes * 8 / max(1e-6, time.perf_counter() - self.t0) / 1000.0

    def audio_seconds(self, rate, frame_bytes=2):
        return self.bytes / float(rate * frame_bytes)

    def running_seconds(self):
        return (time.perf_counter() - self.t0) if self.t0 else 0.0


def be_to_le(payload):
    """L16 大端 → 小端 s16le。"""
    le = bytearray(len(payload))
    le[0::2] = payload[1::2]
    le[1::2] = payload[0::2]
    return bytes(le)


def audio_peak(pcm):
    import array
    n = len(pcm) // 2
    if not n:
        return 0
    a = array.array("h")
    a.frombytes(pcm[:n * 2])
    return max(abs(min(a)), abs(max(a)))


# ============================================================================= 组播 RTP
class MulticastSource(threading.Thread):
    def __init__(self, group, port, iface, rate, on_rtp, on_error=None):
        super().__init__(daemon=True)
        self.group, self.port, self.iface, self.rate = group, port, iface, rate
        self.on_rtp, self.on_error = on_rtp, on_error
        self.running = True
        self.sock = None

    def run(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
            except Exception:
                pass
            s.bind(("", self.port))
            mreq = struct.pack("4s4s", socket.inet_aton(self.group), socket.inet_aton(self.iface))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            s.settimeout(0.3)
            self.sock = s
        except Exception as e:
            if self.on_error:
                self.on_error(f"加入组播失败：{e}（多网卡请指定本机IP）")
            return
        while self.running:
            try:
                data, _ = s.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(data) < 12 or (data[0] >> 6) != 2 or (data[1] & 0x7F) != RTP_PT:
                continue
            seq = struct.unpack("!H", data[2:4])[0]
            ts = struct.unpack("!I", data[4:8])[0]
            self.on_rtp(seq, ts, data[12:])

    def stop(self):
        self.running = False
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass


# ============================================================================= UDP 单播 RTP
class UnicastSource(threading.Thread):
    """接收点对点 UDP RTP：bind 本机端口，收发送端 --unicast 发来的包。"""
    def __init__(self, port, bind_ip, rate, on_rtp, on_error=None):
        super().__init__(daemon=True)
        self.port, self.bind_ip, self.rate = int(port), bind_ip or "0.0.0.0", rate
        self.on_rtp, self.on_error = on_rtp, on_error
        self.running = True
        self.sock = None

    def run(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
            except Exception:
                pass
            s.bind((self.bind_ip, self.port))
            s.settimeout(0.3)
            self.sock = s
        except Exception as e:
            if self.on_error:
                self.on_error(f"单播绑定失败：{e}")
            return
        while self.running:
            try:
                data, _ = s.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(data) < 12 or (data[0] >> 6) != 2 or (data[1] & 0x7F) != RTP_PT:
                continue
            seq = struct.unpack("!H", data[2:4])[0]
            ts = struct.unpack("!I", data[4:8])[0]
            self.on_rtp(seq, ts, data[12:])

    def stop(self):
        self.running = False
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass


# ============================================================================= RTSP 单播
class RtspSource(threading.Thread):
    """RTSP 客户端：UDP 单播 / TCP 交错两种传输，自动回退。"""
    def __init__(self, host, port, rate, on_rtp, on_error=None, prefer_tcp=False):
        super().__init__(daemon=True)
        self.host, self.port, self.rate = host, port, rate
        self.on_rtp, self.on_error = on_rtp, on_error
        self.prefer_tcp = prefer_tcp
        self.running = True
        self.sock = None
        self.udp = None
        self.mode = ""
        self.message = ""

    def _fail(self, m):
        self.message = m
        if self.on_error:
            self.on_error(m)

    def _req(self, c, method, url, cseq, extra=""):
        req = (f"{method} {url} RTSP/1.0\r\nCSeq: {cseq}\r\n"
               f"User-Agent: AI-VOX3-RX/1.0\r\n{extra}\r\n").replace("\r\n\r\n\r\n", "\r\n\r\n")
        c.sendall(req.encode("ascii"))
        resp = b""
        c.settimeout(5)
        while b"\r\n\r\n" not in resp:
            chunk = c.recv(4096)
            if not chunk:
                break
            resp += chunk
        head, _, body = resp.partition(b"\r\n\r\n")
        text = head.decode("ascii", "replace")
        if " 200 " not in text.splitlines()[0]:
            raise RuntimeError(f"{method} 失败: {text.splitlines()[0]}")
        return text, body

    def run(self):
        c = None
        try:
            url = f"rtsp://{self.host}:{self.port}/live"
            c = socket.create_connection((self.host, self.port), timeout=5)
            self.sock = c
            self._req(c, "OPTIONS", url, 1)
            text, sdp = self._req(c, "DESCRIBE", url, 2, "Accept: application/sdp\r\n")
            sess = ""
            # --- SETUP：优先 TCP 交错（VLC/PotPlayer 兼容），失败回 UDP ---
            transports = []
            if self.prefer_tcp:
                transports = ["RTP/AVP/TCP;unicast;interleaved=0-1",
                              "RTP/AVP;unicast;client_port=5006-5007"]
            else:
                transports = ["RTP/AVP;unicast;client_port=5006-5007",
                              "RTP/AVP/TCP;unicast;interleaved=0-1"]
            last_err = None
            for tp in transports:
                try:
                    txt, _ = self._req(c, "SETUP", url + "/track1", 3,
                                       f"Transport: {tp}\r\n")
                    for line in txt.splitlines():
                        if line.lower().startswith("session:"):
                            sess = line.split(":", 1)[1].strip().split(";")[0]
                    if "RTP/AVP/TCP" in tp:
                        self.mode = "tcp"
                    else:
                        self.mode = "udp"
                        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                        self.udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                        self.udp.bind(("", 5006))
                        self.udp.settimeout(0.3)
                    break
                except Exception as e:
                    last_err = e
                    continue
            if not self.mode:
                raise last_err or RuntimeError("SETUP 失败")
            self._req(c, "PLAY", url, 4, f"Session: {sess}\r\n")
            self.message = f"RTSP 已连接（{self.mode.upper()} 单播）"
            # --- 收流 ---
            c.settimeout(0.5)
            pending = b""
            while self.running:
                if self.mode == "udp":
                    try:
                        data, _ = self.udp.recvfrom(2048)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                else:
                    try:
                        chunk = c.recv(4096)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    pending += chunk
                    # TCP 交错帧：$ + channel + 2字节长度 + RTP
                    while len(pending) >= 4:
                        if pending[0] != 0x24:
                            pending = pending[1:]
                            continue
                        ch = pending[1]
                        ln = struct.unpack("!H", pending[2:4])[0]
                        if len(pending) < 4 + ln:
                            break
                        data = pending[4:4 + ln]
                        pending = pending[4 + ln:]
                        if ch == 0 and len(data) >= 12:
                            self._handle_rtp(data)
                    continue
                self._handle_rtp(data)
            try:
                self._req(c, "TEARDOWN", url, 5, f"Session: {sess}\r\n")
            except Exception:
                pass
        except Exception as e:
            self._fail(f"RTSP 连接失败：{e}")
        finally:
            self.stop()

    def _handle_rtp(self, data):
        if len(data) < 12 or (data[0] >> 6) != 2 or (data[1] & 0x7F) != RTP_PT:
            return
        seq = struct.unpack("!H", data[2:4])[0]
        ts = struct.unpack("!I", data[4:8])[0]
        self.on_rtp(seq, ts, data[12:])

    def stop(self):
        self.running = False
        for s in (self.udp, self.sock):
            try:
                if s:
                    s.close()
            except Exception:
                pass


# ============================================================================= HTTP 流
class HttpSource(threading.Thread):
    """HTTP 取流：/live.wav（44B头+裸PCM s16le）、/live.raw（裸PCM）、/live.mp3。"""
    def __init__(self, host, port, path, on_data, on_error=None, chunk=4096):
        super().__init__(daemon=True)
        self.host, self.port, self.path = host, port, path
        self.on_data, self.on_error = on_data, on_error
        self.chunk = chunk
        self.running = True
        self.sock = None
        self.message = ""

    def run(self):
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=5)
            req = (f"GET {self.path} HTTP/1.1\r\nHost: {self.host}:{self.port}\r\n"
                   f"User-Agent: AI-VOX3-RX/1.0\r\nConnection: close\r\n\r\n")
            self.sock.sendall(req.encode("ascii"))
            self.sock.settimeout(0.5)
            buf = b""
            header_done = False
            while self.running:
                try:
                    data = self.sock.recv(self.chunk)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                buf += data
                if not header_done:
                    idx = buf.find(b"\r\n\r\n")
                    if idx < 0:
                        continue
                    head = buf[:idx].decode("ascii", "replace")
                    if " 200 " not in head.splitlines()[0]:
                        raise RuntimeError(head.splitlines()[0])
                    buf = buf[idx + 4:]
                    header_done = True
                    self.message = f"HTTP 已连接 {self.path}"
                if buf:
                    self.on_data(buf)
                    buf = b""
        except Exception as e:
            if self.on_error:
                self.on_error(f"HTTP 取流失败：{e}")
        finally:
            self.stop()

    def stop(self):
        self.running = False
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass


# ============================================================================= 接收端主控
class Receiver:
    def __init__(self, args, on_error=None):
        self.args = args
        self.on_error = on_error or (lambda m: print("[错误]", m))
        self.stats = Stats()
        self.player = None
        self.pb = None
        self.wf = None
        self.source = None
        self.running = False
        self.mode_msg = ""

    def _on_rtp(self, seq, ts, payload):
        st = self.stats
        st.feed(seq, ts, len(payload), self.args.rate)
        pcm = be_to_le(payload)
        pk = audio_peak(pcm)
        if pk > st.peak:
            st.peak = pk
        if self.pb:
            self.pb.push(pcm)
        if self.wf:
            self.wf.writeframes(pcm)

    def _on_http(self, data):
        self.stats.feed_bytes(len(data))
        if self.args.path.lower().startswith("/live.mp3"):
            if self.wf:
                self.wf.write(data)
            return
        # /live.wav /live.raw 都是 s16le 立体声；播放前下混为单声道
        pcm = data
        if self.args.path.lower().startswith("/live.wav") and not self._wav_header_done:
            if len(data) >= 44 and data[:4] == b"RIFF":
                pcm = data[44:]
            self._wav_header_done = True
        pk = audio_peak(pcm[:len(pcm) // 4 * 4])
        if pk > self.stats.peak:
            self.stats.peak = pk
        # 立体声 → 单声道（播放用）
        mono = bytearray(len(pcm) // 4 * 2)
        import array
        a = array.array("h")
        a.frombytes(pcm[:len(pcm) // 4 * 4])
        m = array.array("h", ((a[i] + a[i + 1]) // 2 for i in range(0, len(a), 2)))
        mono[:] = m.tobytes()
        if self.pb:
            self.pb.push(bytes(mono))
        if self.wf and self.args.path.lower().startswith("/live.raw"):
            self.wf.writeframes(pcm)  # raw 模式存原始立体声

    def start(self):
        self.stats.reset()
        self._wav_header_done = False
        # 播放器
        if self.args.play:
            dev = self.args.device if self.args.device is not None else -1
            self.player = WavePlayer(rate=self.args.rate, channels=1, device=dev)
            if self.player.open():
                self.pb = PlaybackThread(self.player)
                self.pb.start()
            else:
                self.player = None
        # 存文件
        if self.args.out:
            try:
                if self.args.path.lower().startswith("/live.mp3") and self.args.mode == "http":
                    self.wf = open(self.args.out, "wb")  # MP3 直接写字节
                else:
                    self.wf = wave.open(self.args.out, "wb")
                    self.wf.setnchannels(1)
                    self.wf.setsampwidth(2)
                    self.wf.setframerate(self.args.rate)
            except Exception as e:
                self.on_error(f"打不开输出文件：{e}")
                self.wf = None
        # 数据源
        if self.args.mode == "multicast":
            iface = self.args.iface or ad_auto_iface()
            self.source = MulticastSource(self.args.group, self.args.port, iface,
                                          self.args.rate, self._on_rtp, self.on_error)
            self.mode_msg = f"组播 {self.args.group}:{self.args.port}（网卡 {iface}）"
        elif self.args.mode == "unicast":
            self.source = UnicastSource(self.args.port, self.args.bind_ip,
                                        self.args.rate, self._on_rtp, self.on_error)
            self.mode_msg = f"UDP 单播 0.0.0.0:{self.args.port}"
        elif self.args.mode == "rtsp":
            self.source = RtspSource(self.args.host, self.args.rtsp_port, self.args.rate,
                                     self._on_rtp, self.on_error, self.args.tcp)
            self.mode_msg = f"RTSP rtsp://{self.args.host}:{self.args.rtsp_port}/live"
        else:
            self.source = HttpSource(self.args.host, self.args.http_port, self.args.path,
                                     self._on_http, self.on_error)
            self.mode_msg = f"HTTP http://{self.args.host}:{self.args.http_port}{self.args.path}"
        self.source.start()
        self.running = True

    def stop(self):
        self.running = False
        if self.source:
            self.source.stop()
            if self.source.is_alive():
                self.source.join(timeout=1.5)
        if self.pb:
            self.pb.stop()
            if self.pb.is_alive():
                self.pb.join(timeout=1.5)
        if self.player:
            self.player.close()
        if self.wf:
            try:
                self.wf.close()
            except Exception:
                pass


def ad_auto_iface():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "0.0.0.0"
    finally:
        s.close()


# ============================================================================= GUI
def run_gui(args):
    import tkinter as tk
    from tkinter import ttk, filedialog
    import ui_theme as th

    root = tk.Tk()
    header, content = th.setup(root, "AI-VOX3 组播/单播接收端",
                               "组播 RTP  ·  RTSP 单播  ·  HTTP 流  ·  v1",
                               size="680x660", minsize=(640, 580))
    th.set_lamp(header, th.FG_MUTED)
    state = {"rx": None}

    # ---- 接收模式 ----
    f0 = th.card(content, "接收模式")
    f0.pack(fill="x", pady=(0, 8))
    v_mode = tk.StringVar(value="multicast")
    for i, (val, txt) in enumerate([("multicast", "组播 RTP"), ("unicast", "UDP 单播"), ("rtsp", "RTSP 单播"), ("http", "HTTP 流")]):
        ttk.Radiobutton(f0, text=txt, variable=v_mode, value=val).grid(row=0, column=i, sticky="w", padx=(6, 18), pady=6)

    # ---- 连接参数 ----
    f1 = th.card(content, "连接参数")
    f1.pack(fill="x", pady=(0, 8))
    v_group = tk.StringVar(value=args.group)
    v_port = tk.StringVar(value=str(args.port))
    v_iface = tk.StringVar(value=ad_auto_iface())
    v_host = tk.StringVar(value="172.16.1.78")
    v_rtsp_port = tk.StringVar(value=str(args.rtsp_port))
    v_http_port = tk.StringVar(value=str(args.http_port))
    v_path = tk.StringVar(value="/live.wav")
    entries = []
    row0 = [("组播地址", v_group, 17, ("multicast",)), ("端口", v_port, 8, ("multicast", "unicast")),
            ("本机网卡IP", v_iface, 17, ("multicast",))]
    col = 0
    for lab, var, w, modes in row0:
        ttk.Label(f1, text=lab, style="Card.TLabel").grid(row=0, column=col, padx=(6, 3), pady=5, sticky="e")
        e = ttk.Entry(f1, textvariable=var, width=w); e.grid(row=0, column=col + 1, pady=5, sticky="w")
        entries.append((e, modes)); col += 2
    row1 = [("设备IP", v_host, 16, ("rtsp", "http")), ("RTSP端口", v_rtsp_port, 7, ("rtsp",)),
            ("HTTP端口", v_http_port, 7, ("http",)), ("HTTP路径", v_path, 13, ("http",))]
    col = 0
    for lab, var, w, modes in row1:
        ttk.Label(f1, text=lab, style="Card.TLabel").grid(row=1, column=col, padx=(6, 3), pady=5, sticky="e")
        e = ttk.Entry(f1, textvariable=var, width=w); e.grid(row=1, column=col + 1, pady=5, sticky="w")
        entries.append((e, modes)); col += 2

    def sync_mode():
        mode = v_mode.get()
        for e, modes in entries:
            e.config(state="normal" if mode in modes else "disabled")
    v_mode.trace_add("write", lambda *_: sync_mode())
    sync_mode()

    # ---- 播放 / 录制 ----
    f2 = th.card(content, "播放 / 录制")
    f2.pack(fill="x", pady=(0, 8))
    devs = ad.list_devices("output")
    dev_labels = [d.label for d in devs] or ["(无输出设备)"]
    v_dev = tk.StringVar()
    cb_dev = ttk.Combobox(f2, textvariable=v_dev, values=dev_labels, width=52, state="readonly")
    if devs:
        cb_dev.current(0)
    cb_dev.grid(row=0, column=0, columnspan=3, padx=4, pady=6, sticky="w")
    v_play = tk.BooleanVar(value=True)
    ttk.Checkbutton(f2, text="实时播放", variable=v_play).grid(row=1, column=0, padx=4, sticky="w")
    v_save = tk.BooleanVar(value=False)
    v_pathout = tk.StringVar(value=os.path.abspath("接收录音.wav"))
    ttk.Checkbutton(f2, text="存文件", variable=v_save).grid(row=1, column=1, sticky="w")
    ttk.Entry(f2, textvariable=v_pathout, width=38).grid(row=1, column=2, sticky="w", padx=4)
    ttk.Button(f2, text="…", width=3, command=lambda: v_pathout.set(
        filedialog.asksaveasfilename(defaultextension=".wav") or v_pathout.get())).grid(row=1, column=3)

    # ---- 电平 ----
    f3 = th.card(content, "实时电平")
    f3.pack(fill="x", pady=(0, 8))
    canvas, bar, txt_db = th.meter(f3, height=26)
    canvas.pack(fill="x", padx=4, pady=4)

    # ---- 按钮 ----
    btns = tk.Frame(content, bg=th.BG)
    btns.pack(fill="x", pady=(0, 8))
    btn_start = ttk.Button(btns, text="▶ 开始接收", style="Accent.TButton")
    btn_start.pack(side="left")
    btn_stop = ttk.Button(btns, text="■ 停止", style="Danger.TButton", state="disabled")
    btn_stop.pack(side="left", padx=8)
    lbl = ttk.Label(btns, text="就绪", style="Muted.TLabel")
    lbl.pack(side="left", padx=6)

    # ---- 统计 ----
    f4 = th.card(content, "接收统计")
    f4.pack(fill="both", expand=True)
    stat = th.stat_text(f4, height=9)
    stat.pack(fill="both", expand=True, padx=4, pady=4)

    def start():
        a = argparse.Namespace(**vars(args))
        a.mode = v_mode.get()
        a.group = v_group.get().strip() or DEFAULT_GROUP
        try:
            a.port = int(v_port.get())
            a.rtsp_port = int(v_rtsp_port.get())
            a.http_port = int(v_http_port.get())
        except ValueError:
            lbl.config(text="端口不合法")
            return
        a.iface = v_iface.get().strip()
        a.bind_ip = "0.0.0.0"
        a.host = v_host.get().strip()
        a.path = v_path.get().strip() or "/live.wav"
        a.play = v_play.get()
        a.out = v_pathout.get() if v_save.get() else ""
        a.device = ad.pick_index(v_dev.get(), "output") if devs else -1
        rx = Receiver(a, on_error=lambda m: root.after(0, lambda: lbl.config(text=m)))
        try:
            rx.start()
        except Exception as e:
            lbl.config(text=f"启动失败：{e}")
            return
        state["rx"] = rx
        btn_start.config(state="disabled")
        btn_stop.config(state="normal")
        th.set_lamp(header, th.GREEN)
        lbl.config(text="接收中：" + rx.mode_msg)

    def stop():
        if state["rx"]:
            state["rx"].stop()
            state["rx"] = None
        btn_start.config(state="normal")
        btn_stop.config(state="disabled")
        th.set_lamp(header, th.FG_MUTED)
        lbl.config(text="已停止")

    btn_start.config(command=start)
    btn_stop.config(command=stop)
    root.protocol("WM_DELETE_WINDOW", lambda: (stop(), root.destroy()))

    def tick():
        rx = state["rx"]
        if rx and rx.running:
            st = rx.stats
            db = 20 * math.log10(st.peak / 32768.0) if st.peak > 0 else -99
            th.update_meter(canvas, bar, txt_db, max(0, db + 60), 60)
            txt_db.config(text=f"{db:6.1f} dBFS")
            st.peak = int(st.peak * 0.6)
            stat.delete("1.0", "end")
            stat.insert("end", (
                f" 模式            {rx.mode_msg}\n"
                f" 包数            {st.pkts}\n"
                f" 丢包            {st.lost} ({st.loss_pct():.2f}%)  乱序 {st.ooo}\n"
                f" 抖动(均值)      {st.jitter_ms():.2f} ms\n"
                f" 码率            {st.kbps():.0f} kbps\n"
                f" 音频时长        {st.audio_seconds(args.rate):.2f} s\n"
                f" 运行时长        {st.running_seconds():.2f} s\n"
            ))
        root.after(200, tick)

    tick()
    root.mainloop()


# ============================================================================= CLI
def run_cli(args):
    rx = Receiver(args)
    rx.start()
    print(f"[接收] {rx.mode_msg}{'  +播放' if args.play else ''}{'  +存 ' + args.out if args.out else ''}")
    t0 = time.perf_counter()
    try:
        while True:
            time.sleep(1.0)
            st = rx.stats
            print(f"  包 {st.pkts}  丢 {st.lost}({st.loss_pct():.2f}%)  抖动 {st.jitter_ms():.1f}ms  "
                  f"{st.kbps():.0f}kbps  音频 {st.audio_seconds(args.rate):.1f}s"
                  + (f"  播放丢包 {rx.pb.drops}" if rx.pb else ""))
            if args.seconds and time.perf_counter() - t0 >= args.seconds:
                break
    except KeyboardInterrupt:
        pass
    finally:
        rx.stop()
    st = rx.stats
    print(f"[完成] {st.pkts} 包 / {st.audio_seconds(args.rate):.2f}s / 丢包 {st.lost}")
    return 0


def main():
    ap = argparse.ArgumentParser(description="AI-VOX3 组播/单播接收端（零依赖）")
    ap.add_argument("--mode", choices=["multicast", "unicast", "rtsp", "http"], default="multicast")
    ap.add_argument("--group", default=DEFAULT_GROUP)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--iface", default="")
    ap.add_argument("--bind-ip", default="0.0.0.0", help="UDP 单播绑定本机 IP")
    ap.add_argument("--host", default="172.16.1.78", help="RTSP/HTTP 设备 IP")
    ap.add_argument("--rtsp-port", type=int, default=8554)
    ap.add_argument("--http-port", type=int, default=8080)
    ap.add_argument("--path", default="/live.wav")
    ap.add_argument("--tcp", action="store_true", help="RTSP 强制 TCP 交错（默认先 UDP）")
    ap.add_argument("--rate", type=int, default=DEFAULT_RATE)
    ap.add_argument("--device", type=int, default=None)
    ap.add_argument("--play", action="store_true")
    ap.add_argument("--seconds", type=float, default=0)
    ap.add_argument("-o", "--out", default="")
    ap.add_argument("--nogui", action="store_true")
    ap.add_argument("--list-devices", action="store_true")
    args = ap.parse_args()

    if args.list_devices:
        for kind, label in (("input", "输入"), ("output", "输出")):
            print(f"=== {label} ===")
            for d in ad.list_devices(kind):
                print("  " + d.label)
        return 0
    if args.nogui or args.seconds > 0:
        try:
            return run_cli(args)
        except Exception as e:
            print("命令行模式出错：", e)
            return 1
    try:
        run_gui(args)
    except Exception as e:
        print("图形界面启动失败：", e)
        print("可改用： python mcast_rx.py --nogui --mode multicast --seconds 10 --play")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
