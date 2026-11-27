#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
flv_relay.py —— 内存 HTTP-FLV 中继（标准库实现）

ffmpeg 编码的 FLV 字节流写入内存环形缓冲，HTTP 客户端通过
  http://<IP>:<port>/live.flv
持续拉取。兼容 VLC / ffplay / OBS / 腾讯直播 / 抖音直播助手 等
所有支持 HTTP-FLV 的播放器与转播软件（SRS 的 http-flv 分发等价物）。

纯标准库 ThreadingHTTPServer，无第三方依赖。
"""
import http.server
import threading
import time

MAX_BUFFER = 8 * 1024 * 1024  # 8MB 环形缓冲，落后太多的客户端自动追到最新


class FlvBuffer:
    def __init__(self, max_size=MAX_BUFFER):
        self.max = max_size
        self.buf = bytearray()
        self.total = 0          # 累计写入字节数
        self.lock = threading.Condition()
        self.clients = 0

    def write(self, data):
        if not data:
            return
        with self.lock:
            self.buf.extend(data)
            self.total += len(data)
            if len(self.buf) > self.max:
                del self.buf[:len(self.buf) - self.max]
            self.lock.notify_all()

    def reader(self):
        """返回一个新的流读取器对象，记录起始偏移。"""
        with self.lock:
            return _Reader(self)

    def close(self):
        with self.lock:
            self.lock.notify_all()


class _Reader:
    def __init__(self, fb):
        self.fb = fb
        self.pos = fb.total  # 从当前位置开始读（实时流）
        self.alive = True

    def read(self, wait_timeout=5.0):
        """阻塞直到有新数据。返回 bytes，超时返回 b''。"""
        fb = self.fb
        deadline = time.time() + wait_timeout
        with fb.lock:
            while self.alive:
                if self.pos < fb.total:
                    # 计算在 buf 中的起始下标
                    oldest = fb.total - len(fb.buf)
                    if self.pos < oldest:
                        self.pos = oldest  # 落后太多，跳到最新
                    off = self.pos - oldest
                    data = bytes(fb.buf[off:])
                    self.pos = fb.total
                    return data
                remain = deadline - time.time()
                if remain <= 0:
                    return b""
                fb.lock.wait(min(remain, 0.5))
            return b""


def make_handler(fb, path="/live.flv"):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass  # 静默

        def do_GET(self):
            p = self.path.split("?", 1)[0]
            if p in (path, "/", "/live"):
                tries = 0
                with fb.lock:
                    while fb.total == 0 and tries < 60:
                        fb.lock.wait(0.25)
                        tries += 1
                if fb.total == 0:
                    self.send_error(503, "no stream yet")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/x-flv")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                r = fb.reader()
                with fb.lock:
                    fb.clients += 1
                try:
                    while True:
                        data = r.read(wait_timeout=5.0)
                        if not data:
                            break
                        self.wfile.write(data)
                        self.wfile.flush()
                except Exception:
                    pass
                finally:
                    with fb.lock:
                        fb.clients -= 1
            else:
                self.send_error(404)

    return Handler


class FlvHttpServer:
    """启动 HTTP-FLV 拉流服务，返回实例。调用 .buffer.write(flvbytes) 喂数据。"""

    def __init__(self, port, path="/live.flv"):
        self.port = int(port)
        self.buffer = FlvBuffer()
        import functools
        handler = make_handler(self.buffer, path)
        self.httpd = http.server.ThreadingHTTPServer(("0.0.0.0", self.port), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        try:
            self.buffer.close()
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass

    def url(self, ip="<本机IP>"):
        return "http://%s:%d/live.flv" % (ip, self.port)


if __name__ == "__main__":
    # 自测：起服务，用 ffplay 拉（需另开），这里只验证服务能启动
    import sys, time
    srv = FlvHttpServer(8091).start()
    print("HTTP-FLV:", srv.url())
    print("用 ffplay 打开上面的地址；本进程保持 5 秒")
    srv.buffer.write(b"FLV\x01\x05\x00\x00\x00\x09\x00\x00\x00\x00")
    time.sleep(5)
    srv.stop()
    print("done")
