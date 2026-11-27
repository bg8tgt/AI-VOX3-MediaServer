#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cache_manager.py —— 缓存扫描与自动清理（单一事实来源）

职责：
  · 扫描四类缓存：HLS 分片 / 录制文件 / 日志 / 临时文件 / 拉流客户端录制
  · 统计各类文件数、占用字节、最旧/最新修改时间
  · 定时 + 容量双触发自动清理
  · 手动清理（保留期保护，避免误删正在使用的流）

安全边界（删除不可逆，必须守死）：
  1. 只删白名单根目录下的文件（os.path.commonpath 校验，防路径穿越）
  2. 只删白名单扩展名文件，绝不删目录本身
  3. 默认保留最近 keep_minutes 分钟内的文件（HLS 正在滚动，保护最新分片）
  4. 容量触发按 mtime 升序删最旧，降到阈值的 80% 即停（避免抖动）
  5. 单个文件删除失败（被占用/权限）逐个降级记录，不中断整批、不崩溃

纯标准库，无第三方依赖。可被 zlm_server / WEB / 单测独立引用。
"""
import os
import time
import threading
import tempfile

# ---------------------------------------------------------------- 常量（单一事实来源）
MB = 1024 * 1024

CATEGORIES = ("hls", "record", "log", "temp", "tester")
LABELS = {
    "hls": "HLS 分片",
    "record": "录制文件",
    "log": "运行日志",
    "temp": "临时文件",
    "tester": "拉流录制",
}

# 各类允许删除的扩展名（小写）。tester 也含 mp4/flv，兼容客户端多格式录制。
EXT_WHITELIST = {
    "hls": (".ts", ".m3u8"),
    "record": (".ts", ".mp4", ".flv", ".mkv"),
    "log": (".log",),
    "temp": (".tmp", ".ts", ".log", ".m3u8"),
    "tester": (".ts", ".mp4", ".flv", ".mkv"),
}

DEFAULT_CFG = {
    "enabled": True,          # 自动清理总开关
    "keep_minutes": 30,       # 保留时长（分钟）：定时清理只删比这更旧的文件
    "max_mb": 512,            # 单类容量阈值（MB）：超限强制删最旧
    "interval_sec": 300,      # 自动扫描间隔（秒）
}


def default_tester_dir():
    """拉流客户端默认录制缓存目录（与 stream_tester 共用约定）。"""
    return os.path.join(tempfile.gettempdir(), "zlm_tester_rec")


def classify(path, hls_root, tester_dir):
    """把绝对路径归类到缓存类别；不属于任何类返回 None。

    分类按优先级：HLS 目录 > 拉流录制目录 > 录制文件(zlm_*) > 日志 > 其它临时。
    """
    p = os.path.abspath(path)
    name = os.path.basename(p).lower()
    ext = os.path.splitext(name)[1]
    hls_abs = os.path.abspath(hls_root)
    tester_abs = os.path.abspath(tester_dir)

    def _inside(root):
        try:
            return os.path.commonpath([root, p]) == root
        except ValueError:
            return False

    if _inside(hls_abs) and ext in EXT_WHITELIST["hls"]:
        return "hls"
    if _inside(tester_abs) and ext in EXT_WHITELIST["tester"]:
        return "tester"
    if name.startswith("zlm_") and ext in EXT_WHITELIST["record"]:
        return "record"
    if ext == ".log" or name.startswith(("_build", "_tmp_", "_wb_")):
        return "log"
    if name.startswith("zlm_") or name.startswith("_"):
        return "temp"
    return None


class CacheManager:
    """缓存扫描 + 定时/容量双触发清理。所有 Tk/网络无关，可独立单测。"""

    def __init__(self, hls_root, temp_root=None, tester_dir=None, cfg=None, on_log=None):
        self.hls_root = os.path.abspath(hls_root or os.path.join(tempfile.gettempdir(), "zlm_hls"))
        self.temp_root = os.path.abspath(temp_root or tempfile.gettempdir())
        self.tester_dir = os.path.abspath(tester_dir or default_tester_dir())
        self.on_log = on_log or (lambda s: None)
        self.cfg = dict(DEFAULT_CFG)
        if cfg:
            self.configure(cfg, persist=False)
        self._stop = threading.Event()
        self._thread = None
        self._scan_lock = threading.Lock()   # 防止定时与手动清理并发重复删
        self.last_run = 0.0
        self.last_result = {}

    # ---------------------------------------------------------------- 配置
    def config(self):
        """返回配置副本（外部改动不影响内部）。"""
        return dict(self.cfg)

    def configure(self, patch, persist=True):
        """校验并应用配置，返回 (ok, msg)。非法值回退到当前值，不崩。"""
        if not isinstance(patch, dict):
            return False, "配置必须是对象"
        changed = {}
        for k in ("enabled", "keep_minutes", "max_mb", "interval_sec"):
            if k not in patch:
                continue
            v = patch[k]
            try:
                if k == "enabled":
                    if isinstance(v, str):
                        v = v.strip().lower() in ("1", "true", "yes", "on")
                    v = bool(v)
                elif k == "interval_sec":
                    v = max(30, min(86400, int(v)))     # 30s ~ 1day
                elif k == "keep_minutes":
                    v = max(0, min(10080, int(v)))      # 0 ~ 7day
                else:  # max_mb
                    v = max(1, min(102400, int(v)))     # 1MB ~ 100GB
            except (ValueError, TypeError):
                return False, "%s 数值非法" % k
            changed[k] = v
        self.cfg.update(changed)
        if persist and changed:
            self._persist()
        return True, "已更新"

    def _persist(self):
        """由外部注入的回调持久化；zlm_server 接入时设置。"""
        try:
            if getattr(self, "_persist_cb", None):
                self._persist_cb(self.config())
        except Exception as e:
            self.on_log("[缓存] 配置持久化失败: %s" % e)

    # ---------------------------------------------------------------- 扫描
    def _iter_files(self):
        """产出 (abs_path, category, size, mtime)，去重、白名单、根目录校验。"""
        seen = set()
        roots = [self.hls_root, self.temp_root, self.tester_dir]
        for root in roots:
            if not os.path.isdir(root):
                continue
            for dirpath, _dirs, files in os.walk(root):
                for fn in files:
                    fp = os.path.abspath(os.path.join(dirpath, fn))
                    if fp in seen:
                        continue
                    # 安全：必须在某个允许根目录内
                    if not any(self._inside(fp, r) for r in roots):
                        continue
                    cat = classify(fp, self.hls_root, self.tester_dir)
                    if not cat or os.path.splitext(fn)[1].lower() not in EXT_WHITELIST[cat]:
                        continue
                    try:
                        st = os.stat(fp)
                    except OSError:
                        continue
                    seen.add(fp)
                    yield fp, cat, st.st_size, st.st_mtime

    @staticmethod
    def _inside(path, root):
        try:
            return os.path.commonpath([root, path]) == root
        except ValueError:
            return False

    def scan(self):
        """返回统计：{categories:{cat:{count,bytes,oldest,newest}}, total_bytes, total_files}。"""
        cats = {c: {"count": 0, "bytes": 0, "oldest": 0.0, "newest": 0.0} for c in CATEGORIES}
        for _fp, cat, size, mtime in self._iter_files():
            d = cats[cat]
            d["count"] += 1
            d["bytes"] += size
            d["oldest"] = min(d["oldest"] or mtime, mtime)
            d["newest"] = max(d["newest"], mtime)
        total_bytes = sum(d["bytes"] for d in cats.values())
        total_files = sum(d["count"] for d in cats.values())
        return {
            "categories": cats,
            "total_bytes": total_bytes,
            "total_files": total_files,
            "labels": dict(LABELS),
            "config": self.config(),
            "last_run": self.last_run,
            "last_result": dict(self.last_result),
        }

    # ---------------------------------------------------------------- 清理
    def clean(self, categories=None, before=None, force=False):
        """清理缓存。

        categories: None=全部，或类别列表。
        before:     Unix 时间戳，只删 mtime < before 的文件；None=按保留期。
        force:      True 时忽略保留期，删除所有匹配文件（WEB「强制清空」需二次确认）。
        返回 {deleted, bytes, errors, by_cat, skipped}。
        """
        with self._scan_lock:
            cats = list(categories) if categories else list(CATEGORIES)
            cats = [c for c in cats if c in CATEGORIES]
            if before is None:
                # force=强制清空：时间戳设为无穷大，使所有文件 mtime < before 全部命中。
                # 非 force：按保留期，只删比 keep_minutes 更旧的文件。
                before = float("inf") if force else (time.time() - self.cfg["keep_minutes"] * 60)
            result = {"deleted": 0, "bytes": 0, "errors": [],
                      "by_cat": {c: 0 for c in cats}, "skipped": 0}
            for fp, cat, size, mtime in self._iter_files():
                if cat not in cats:
                    continue
                if mtime >= before:
                    result["skipped"] += 1
                    continue
                try:
                    os.remove(fp)
                    result["deleted"] += 1
                    result["bytes"] += size
                    result["by_cat"][cat] = result["by_cat"].get(cat, 0) + 1
                except OSError as e:
                    result["errors"].append("%s: %s" % (os.path.basename(fp), e))
            self.last_run = time.time()
            self.last_result = {k: v for k, v in result.items() if k != "errors"}
            self.last_result["errors"] = len(result["errors"])
            if result["errors"][:3]:
                self.on_log("[缓存] 删除失败 %d 个，例: %s" %
                            (len(result["errors"]), "; ".join(result["errors"][:3])))
            return result

    def _capacity_sweep(self):
        """容量触发：单类超过 max_mb 时按 mtime 升序删最旧，降到 80% 停。"""
        threshold = self.cfg["max_mb"] * MB
        target = threshold * 0.8
        info = self.scan()
        for cat in CATEGORIES:
            d = info["categories"][cat]
            if d["bytes"] <= threshold:
                continue
            files = sorted(
                ((m, fp, sz) for fp, c, sz, m in self._iter_files() if c == cat),
                key=lambda x: x[0])
            freed = 0
            need = d["bytes"] - target
            for m, fp, sz in files:
                if freed >= need:
                    break
                try:
                    os.remove(fp)
                    freed += sz
                except OSError:
                    pass
            if freed:
                self.on_log("[缓存] 容量触发：%s 释放 %.1f MB" % (LABELS[cat], freed / MB))

    def _tick(self):
        if not self.cfg["enabled"]:
            return
        # 1) 定时：删除超过保留期的文件
        r = self.clean()
        if r["deleted"]:
            self.on_log("[缓存] 定时清理：删除 %d 个，释放 %.1f MB" %
                        (r["deleted"], r["bytes"] / MB))
        # 2) 容量：超限强制清理最旧
        self._capacity_sweep()

    # ---------------------------------------------------------------- 线程
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="cache-cleaner", daemon=True)
        self._thread.start()

    def _loop(self):
        while not self._stop.wait(self.cfg["interval_sec"]):
            try:
                self._tick()
            except Exception as e:
                self.on_log("[缓存] 自动清理异常: %s" % e)

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None
