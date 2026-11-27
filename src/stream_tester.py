#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
stream_tester.py —— AI-VOX3 拉流测试客户端 v10.2（独立 EXE）
=====================================================================================
用途：给流媒体服务器做「拉得通、解得了、音画正常」的独立验证工具。
与服务端解耦：只吃 URL，不依赖服务端 API（可选从服务端自动拉取地址簿）。

功能：
  · 全协议：HTTP-TS / HTTP-FLV / WebSocket-FLV / HLS(m3u8) / RTSP / RTMP /
            UDP 组播 / UDP 单播 / SRT，输入任意 URL 即可测试。
  · 探测：ffprobe 拉流元信息（封装/视频编码/分辨率/帧率/音频编码/采样率/声道）。
  · 播放：ffplay 低延迟参数；可调窗口大小、静音、超时。
  · 录制：ffmpeg -c copy 存本地（不重编码）。
  · 统计：探测时长、字节速率（ffmpeg -f null 读流统计）、错误日志。
  · 便捷：协议预设一键填模板；从服务端 getAddressBook 自动拉地址（可选）。
  · GUI + CLI 双模式。

用法：
  python stream_tester.py                                  # GUI
  python stream_tester.py --probe http://127.0.0.1:8090/live/ch1.ts
  python stream_tester.py --play  http://127.0.0.1:8090/live/ch1.flv
  python stream_tester.py --record http://127.0.0.1:8090/live/ch1.ts -o out.ts -t 10
  python stream_tester.py --probe --play --seconds 8 --url http://127.0.0.1:8090/live/ch1.ts
"""
import argparse
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

APP_TITLE = "AI-VOX3 拉流测试客户端 v10.2"
VERSION = "10.2.0"

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# 协议预设：(标签, URL 模板)。{ip}/{port}/{stream} 由界面上的全局参数替换。
PRESETS = [
    ("HTTP-TS",   "http://{ip}:{port}/live/{stream}.ts"),
    ("HTTP-FLV",  "http://{ip}:{port}/live/{stream}.flv"),
    ("HLS",       "http://{ip}:{port}/live/{stream}/index.m3u8"),
    ("RTSP",      "rtsp://{ip}:8554/live/{stream}"),
    ("RTMP",      "rtmp://{ip}:1935/live/{stream}"),
    ("UDP组播",   "udp://@{group}:{mport}"),
    ("UDP单播",   "udp://{ip}:{mport}"),
    ("SRT",       "srt://{ip}:{sport}?mode=listener"),
]


# ---------------------------------------------------------------- 工具函数
def find_bin(name):
    """查同目录 → PATH → 常见安装目录（含本机 D 盘 ffmpeg），自包含不依赖 av_server。"""
    import glob
    from shutil import which
    exe = name + (".exe" if os.name == "nt" else "")
    base = os.path.dirname(os.path.abspath(sys.argv[0]))
    cands = [os.path.join(base, exe), os.path.join(base, name, "bin", exe)]
    try:
        p = which(name)
        if p:
            cands.append(p)
    except Exception:
        pass
    if os.name == "nt":
        for pat in (r"D:\迅雷下载\ffmpeg-*\\bin\\" + exe,
                    r"C:\ffmpeg\bin\\" + exe, r"C:\tools\ffmpeg\bin\\" + exe,
                    r"C:\Program Files\ffmpeg\bin\\" + exe,
                    os.path.expanduser(r"~\scoop\apps\ffmpeg\current\bin\\" + exe)):
            cands += sorted(glob.glob(pat), reverse=True)
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return ""


def find_ffmpeg():
    return find_bin("ffmpeg")


def find_ffprobe():
    ff = find_ffmpeg()
    if ff:
        cand = os.path.join(os.path.dirname(ff),
                            "ffprobe.exe" if os.name == "nt" else "ffprobe")
        if os.path.isfile(cand):
            return cand
    return find_bin("ffprobe")


def find_ffplay():
    ff = find_ffmpeg()
    if ff:
        cand = os.path.join(os.path.dirname(ff),
                            "ffplay.exe" if os.name == "nt" else "ffplay")
        if os.path.isfile(cand):
            return cand
    return find_bin("ffplay")


def auto_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def probe(url, timeout=8.0):
    """ffprobe 拉流元信息，返回 (ok, info_dict_or_error_str)。不抛异常。"""
    fp = find_ffprobe()
    if not fp:
        return False, "未找到 ffprobe（请安装 ffmpeg 完整版）"
    cmd = [fp, "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
           "-rw_timeout", str(int(timeout * 1000000)),
           "-analyzeduration", str(int(timeout * 1000000)),
           "-probesize", "5000000", url]
    t0 = time.time()
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout + 5, creationflags=CREATE_NO_WINDOW)
        el = time.time() - t0
    except subprocess.TimeoutExpired:
        return False, "探测超时（%.1fs），URL 不可达或流未就绪" % timeout
    except Exception as e:
        return False, "探测异常: %s" % e
    txt = (p.stdout or b"").decode("utf-8", "replace")
    err = (p.stderr or b"").decode("utf-8", "replace").strip()
    if not txt.strip():
        return False, "探测无输出（exit=%s）: %s" % (p.returncode, err[:200] or "空")
    try:
        data = json.loads(txt)
    except Exception as e:
        return False, "探测结果解析失败: %s" % e
    streams = data.get("streams") or []
    vid = next((s for s in streams if s.get("codec_type") == "video"), None)
    aud = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format") or {}
    info = {
        "elapsed": round(el, 2),
        "format": fmt.get("format_name", "-"),
        "duration": fmt.get("duration", "-"),
        "bitrate": fmt.get("bit_rate", "-"),
        "video": "-", "audio": "-", "resolution": "-", "fps": "-",
        "streams": len(streams),
    }
    if vid:
        info["video"] = vid.get("codec_name", "?")
        info["resolution"] = "%sx%s" % (vid.get("width", "?"), vid.get("height", "?"))
        fps = vid.get("avg_frame_rate") or vid.get("r_frame_rate") or ""
        info["fps"] = fps if "/" not in fps else _simplify_fps(fps)
    if aud:
        info["audio"] = "%s/%sHz/%sch" % (
            aud.get("codec_name", "?"), aud.get("sample_rate", "?"),
            aud.get("channels", "?"))
    return True, info


def _simplify_fps(s):
    try:
        a, b = s.split("/", 1)
        v = float(a) / float(b)
        return "%.2f" % v
    except Exception:
        return s


def play(url, noaudio=False, width=960, height=540, timeout=0, smooth=True):
    """启动 ffplay 播放，返回 Popen（非阻塞）；失败返回 None。

    smooth=True（默认，多流稳定优先）：
      保留适度网络缓冲 + 断线自动重连，容忍局域网抖动和多路并发争抢，
      代价是首帧/恢复延迟略增（约 0.3~1s）。
    smooth=False（极低延迟优先）：
      原 nobuffer 配置，适合单路、链路质量高的场景。
    """
    fp = find_ffplay()
    if not fp:
        return None
    if smooth:
        cmd = [fp, "-hide_banner", "-loglevel", "warning",
               # genpts 修复无时间戳 TS；discardcorrupt 丢弃坏包避免花屏累积
               "-fflags", "+genpts+discardcorrupt",
               "-rtbufsize", "64M",           # 实时输入缓冲上限，吸收突发
               "-reconnect", "1", "-reconnect_streamed", "1",
               "-reconnect_delay_max", "3",   # HTTP/RTSP 断线自动重连
               "-analyzeduration", "1000000", "-probesize", "2000000",
               "-sync", "audio", "-window_title", APP_TITLE]
    else:
        cmd = [fp, "-hide_banner", "-loglevel", "warning",
               "-fflags", "+nobuffer+fastseek+flush_packets",
               "-flags", "low_delay", "-framedrop",
               "-analyzeduration", "0", "-probesize", "32768",
               "-sync", "ext", "-window_title", APP_TITLE]
    if noaudio:
        cmd += ["-an"]
    if width and height:
        cmd += ["-x", str(width), "-y", str(height)]
    if timeout and timeout > 0:
        cmd += ["-t", str(timeout)]
    cmd += [url]
    try:
        return subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
    except Exception:
        return None


def measure(url, seconds=3):
    """用 ffmpeg -f null 读流若干秒，统计实际字节速率。返回 (ok, dict)。"""
    ff = find_ffmpeg()
    if not ff:
        return False, "未找到 ffmpeg"
    cmd = [ff, "-hide_banner", "-v", "error", "-rw_timeout", "8000000",
           "-i", url, "-t", str(seconds), "-f", "null", "-"]
    t0 = time.time()
    try:
        p = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           timeout=seconds + 10, creationflags=CREATE_NO_WINDOW)
        el = time.time() - t0
        err = (p.stderr or b"").decode("utf-8", "replace").strip()
        return True, {"elapsed": round(el, 2), "exit": p.returncode,
                      "error": err[:300]}
    except subprocess.TimeoutExpired:
        return False, "读流超时"
    except Exception as e:
        return False, str(e)


def record(url, out, seconds=0):
    """ffmpeg -c copy 录制，返回 Popen。"""
    ff = find_ffmpeg()
    if not ff:
        return None
    cmd = [ff, "-hide_banner", "-loglevel", "warning", "-y",
           "-rw_timeout", "8000000", "-i", url, "-c", "copy"]
    if seconds and seconds > 0:
        cmd += ["-t", str(seconds)]
    cmd += [out]
    try:
        return subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
    except Exception:
        return None


def fetch_server_urls(api_base, timeout=3.0):
    """可选：从服务端 getAddressBook / getChannelList 拉地址簿。"""
    base = api_base.rstrip("/")
    urls = []
    for endpoint in (base + "/index/api/getAddressBook",
                     base + "/index/api/getChannelList"):
        try:
            with urllib.request.urlopen(endpoint, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            payload = data.get("data")
            urls.extend(_extract_urls(payload))
        except Exception:
            pass
    return list(dict.fromkeys(urls))


def _extract_urls(obj, out=None):
    if out is None:
        out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str) and ("://" in v) and any(
                    v.startswith(p) for p in ("http", "https", "ws", "rtsp", "rtmp", "udp", "srt")):
                out.append(v)
            else:
                _extract_urls(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _extract_urls(v, out)
    return out


# ---------------------------------------------------------------- GUI
def run_gui():
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog
    import ui_theme as th

    root = tk.Tk()
    th.setup(root, APP_TITLE, size="860x720", minsize=(760, 600))

    main = ttk.Frame(root, padding=8)
    main.pack(fill="both", expand=True)

    # ---- 输入区
    card_in = th.card(main, "拉流地址")
    card_in.pack(fill="x", pady=(0, 6))
    url_var = tk.StringVar(value="http://127.0.0.1:8090/live/ch1.ts")
    ttk.Label(card_in, text="URL").grid(row=0, column=0, sticky="w", padx=4, pady=4)
    url_entry = ttk.Entry(card_in, textvariable=url_var, width=74)
    url_entry.grid(row=0, column=1, columnspan=5, sticky="ew", padx=4, pady=4)

    ip_var = tk.StringVar(value=auto_ip())
    port_var = tk.StringVar(value="8090")
    stream_var = tk.StringVar(value="ch1")
    group_var = tk.StringVar(value="239.255.43.100")
    mport_var = tk.StringVar(value="6001")
    sport_var = tk.StringVar(value="9000")
    params = [("IP", ip_var, 10), ("端口", port_var, 8), ("流名", stream_var, 10),
              ("组播组", group_var, 18), ("UDP端口", mport_var, 8), ("SRT端口", sport_var, 8)]
    for i, (lab, var, w) in enumerate(params):
        ttk.Label(card_in, text=lab).grid(row=1, column=i if i < 3 else 4,
                                          sticky="w", padx=4, pady=2)
        ttk.Entry(card_in, textvariable=var, width=w).grid(
            row=2, column=i if i < 3 else 4, sticky="w", padx=4, pady=2)

    def apply_preset(idx=0):
        tmpl = PRESETS[idx][1]
        url_var.set(tmpl.format(ip=ip_var.get(), port=port_var.get(),
                                stream=stream_var.get(), group=group_var.get(),
                                mport=mport_var.get(), sport=sport_var.get()))

    preset_names = [p[0] for p in PRESETS]
    preset_var = tk.StringVar(value=preset_names[0])
    ttk.Label(card_in, text="协议预设").grid(row=1, column=3, sticky="w", padx=4)
    pcb = ttk.Combobox(card_in, textvariable=preset_var, values=preset_names,
                       state="readonly", width=12)
    pcb.grid(row=2, column=3, sticky="w", padx=4)
    pcb.bind("<<ComboboxSelected>>", lambda e: apply_preset(preset_names.index(preset_var.get())))
    ttk.Button(card_in, text="填入模板", command=lambda: apply_preset(
        preset_names.index(preset_var.get()))).grid(row=2, column=7, sticky="w", padx=4)
    card_in.columnconfigure(1, weight=1)

    # ---- 操作区
    card_op = th.card(main, "测试操作")
    card_op.pack(fill="x", pady=(0, 6))
    noaudio_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(card_op, text="播放静音", variable=noaudio_var).grid(row=0, column=0, padx=4)
    seconds_var = tk.StringVar(value="0")
    ttk.Label(card_op, text="播放/录制秒数(0=不限)").grid(row=0, column=1, padx=4)
    ttk.Entry(card_op, textvariable=seconds_var, width=8).grid(row=0, column=2, padx=4)
    # v11：录制完成后自动删除本次文件（拉流只是验证，不留磁盘垃圾）
    delete_after_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(card_op, text="录制后删除文件", variable=delete_after_var).grid(row=1, column=0, padx=4, sticky="w")
    # v12：多流稳定播放（默认勾选）；取消则用极低延迟参数
    smooth_var = tk.BooleanVar(value=True)
    ttk.Checkbutton(card_op, text="稳定播放(多流防卡顿/断线重连)", variable=smooth_var).grid(row=1, column=1, columnspan=3, padx=4, sticky="w")

    log_q = queue.Queue()

    def log(s):
        log_q.put(str(s))

    def _seconds():
        try:
            return int(seconds_var.get() or 0)
        except Exception:
            return 0

    def do_probe():
        url = url_var.get().strip()
        if not url:
            messagebox.showwarning(APP_TITLE, "请先填写 URL")
            return
        log("探测中: " + url)

        def work():
            ok, info = probe(url)
            if ok:
                log("探测成功：%s / 视频 %s %s @%s fps / 音频 %s / 码率 %s / 耗时 %ss" % (
                    info["format"], info["video"], info["resolution"],
                    info["fps"], info["audio"], info["bitrate"], info["elapsed"]))
            else:
                log("探测失败: " + str(info))

        threading.Thread(target=work, daemon=True).start()

    def do_play():
        url = url_var.get().strip()
        if not url:
            messagebox.showwarning(APP_TITLE, "请先填写 URL")
            return
        p = play(url, noaudio=noaudio_var.get(), timeout=_seconds(), smooth=smooth_var.get())
        if not p:
            messagebox.showerror(APP_TITLE, "未找到 ffplay，请先安装 ffmpeg 完整版")
            return
        setattr(root, "_player", p)
        log("已启动播放: " + url)
        threading.Thread(target=lambda: _watch_proc(p, "播放"), daemon=True).start()

    def do_measure():
        url = url_var.get().strip()
        secs = max(1, _seconds() or 3)
        log("读流测速 %ss: %s" % (secs, url))

        def work():
            ok, info = measure(url, secs)
            log(("读流完成: 耗时 %ss" % info["elapsed"]) if ok else ("读流失败: " + str(info)))

        threading.Thread(target=work, daemon=True).start()

    def do_record():
        url = url_var.get().strip()
        if not url:
            messagebox.showwarning(APP_TITLE, "请先填写 URL")
            return
        out = filedialog.asksaveasfilename(
            title="录制保存到", defaultextension=".ts",
            filetypes=[("MPEG-TS", "*.ts"), ("MP4", "*.mp4"), ("FLV", "*.flv"), ("全部", "*.*")])
        if not out:
            return
        p = record(url, out, _seconds())
        if not p:
            messagebox.showerror(APP_TITLE, "未找到 ffmpeg")
            return
        setattr(root, "_recorder", p)
        log("录制中 -> " + out)
        # v11：录制结束后按勾选删除本次文件（后台等待 + 结果入队，Tk 操作留主线程）
        delete_after = delete_after_var.get()
        def watch_and_maybe_delete(proc= p, path=out, delete=delete_after):
            try:
                proc.wait()
            except Exception:
                pass
            if delete:
                try:
                    if os.path.exists(path):
                        os.remove(path)
                        log_q.put("[录制后删除] 已删除 " + path)
                    else:
                        log_q.put("[录制后删除] 文件不存在: " + path)
                except OSError as e:
                    log_q.put("[录制后删除] 失败: %s" % e)
            else:
                log_q.put("[录制完成] exit=%s -> %s" % (proc.returncode, path))
        threading.Thread(target=watch_and_maybe_delete, daemon=True).start()

    def do_fetch():
        def work():
            urls = fetch_server_urls("http://" + ip_var.get() + ":" + port_var.get())
            if not urls:
                log("未从服务端拉到地址（检查 IP/端口，或手动填 URL）")
                return
            dlg_urls.set(urls)
            log("从服务端拉到 %d 个地址" % len(urls))
        threading.Thread(target=work, daemon=True).start()

    def _watch_proc(p, tag):
        try:
            err = p.stderr.read() if p.stderr else b""
            p.wait()
            txt = (err or b"").decode("utf-8", "replace").strip()
            log("%s结束(exit=%s)%s" % (tag, p.returncode,
                                        ("；" + txt[:200]) if txt else ""))
        except Exception as e:
            log("%s监控异常: %s" % (tag, e))

    btn_row = 0
    for text, cmd in (("探测", do_probe), ("播放", do_play),
                      ("读流测速", do_measure), ("录制", do_record),
                      ("拉服务端地址", do_fetch)):
        ttk.Button(card_op, text=text, command=cmd).grid(row=btn_row, column=3 + btn_row, padx=3)
        btn_row += 1

    # ---- 地址列表（服务端拉取）
    card_urls = th.card(main, "服务端地址")
    card_urls.pack(fill="x", pady=(0, 6))
    dlg_urls = tk.StringVar(value=[])
    url_list = tk.Listbox(card_urls, height=4, bg=th.BG_ELEV, fg=th.FG,
                          selectbackground=th.CYAN, selectforeground=th.BG)
    url_list.pack(fill="x", padx=4, pady=4)

    def on_pick_url(e):
        sel = url_list.curselection()
        if sel:
            url_var.set(url_list.get(sel[0]))

    url_list.bind("<<ListboxSelect>>", on_pick_url)

    def _refresh_urls():
        url_list.delete(0, "end")
        for u in dlg_urls.get():
            url_list.insert("end", u)

    def poll_urls():
        _refresh_urls()
        root.after(1000, poll_urls)

    root.after(1000, poll_urls)

    # ---- 日志
    card_log = th.card(main, "测试日志")
    card_log.pack(fill="both", expand=True)
    log_text = tk.Text(card_log, height=12, bg=th.BG_ELEV, fg=th.FG,
                       insertbackground=th.CYAN, wrap="word", font=th.MONO_SM)
    log_text.pack(fill="both", expand=True, padx=4, pady=4)

    def drain_log():
        try:
            while True:
                line = log_q.get_nowait()
                log_text.insert("end", time.strftime("[%H:%M:%S] ") + line + "\n")
                log_text.see("end")
        except queue.Empty:
            pass
        root.after(300, drain_log)

    root.after(300, drain_log)
    log("就绪。ffmpeg=%s  ffplay=%s" % (find_ffmpeg() or "未找到", find_ffplay() or "未找到"))
    root.mainloop()


# ---------------------------------------------------------------- CLI
def run_cli(args):
    url = args.url
    if not url:
        print("请提供 --url")
        return 2
    if args.probe or (not args.play and not args.record_to):
        ok, info = probe(url, timeout=args.timeout)
        if ok:
            print("[探测成功]")
            for k in ("format", "video", "resolution", "fps", "audio",
                      "bitrate", "duration", "elapsed"):
                print("  %-10s %s" % (k, info.get(k)))
        else:
            print("[探测失败]", info)
    if args.play:
        print("[播放] " + url)
        p = play(url, noaudio=args.noaudio, timeout=args.seconds or 0,
                 smooth=not args.low_latency)
        if not p:
            print("未找到 ffplay")
            return 3
        try:
            p.wait()
        except KeyboardInterrupt:
            p.terminate()
    if args.record_to:
        print("[录制] %s -> %s" % (url, args.record_to))
        p = record(url, args.record_to, args.seconds or 0)
        if not p:
            print("未找到 ffmpeg")
            return 3
        p.wait()
        # v11：--delete-after-record 时录制结束即删除本次文件
        if args.delete_after_record:
            try:
                if os.path.exists(args.record_to):
                    os.remove(args.record_to)
                    print("[录制后删除] 已删除 " + args.record_to)
            except OSError as e:
                print("[录制后删除] 失败: %s" % e)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="AI-VOX3 拉流测试客户端 v10.2")
    ap.add_argument("--url", help="拉流地址")
    ap.add_argument("--probe", action="store_true", help="仅探测")
    ap.add_argument("--play", action="store_true", help="播放")
    ap.add_argument("--record", dest="record_to", help="录制到文件")
    ap.add_argument("--delete-after-record", action="store_true",
                    help="录制结束后自动删除本次录制文件")
    ap.add_argument("--noaudio", action="store_true", help="播放静音")
    ap.add_argument("--low-latency", action="store_true",
                    help="极低延迟播放（单路高质链路）；默认稳定模式防多流卡顿")
    ap.add_argument("--seconds", type=int, default=0, help="播放/录制秒数")
    ap.add_argument("--timeout", type=float, default=8.0, help="探测超时秒数")
    ap.add_argument("--nogui", action="store_true", help="命令行模式")
    args = ap.parse_args(argv)
    if args.nogui or any([args.probe, args.play, args.record_to]):
        return run_cli(args)
    try:
        run_gui()
        return 0
    except Exception as e:
        print("GUI 启动失败: %s" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
