# -*- coding: utf-8 -*-
"""v7.5 功能可达性回归测试：合并导航后，任何一个原功能都必须仍然可达、可用。

A. 桌面端：14 个原功能页一键直达，对应选项卡被选中且页面/关键控件可见。
B. WEB 端：10 个功能面板全部被「合并视图 + 功能直达」覆盖；所有 onclick 函数
   有定义、所有 $('id') 有对应元素；应用 JS 无残缺。
C. 后端链路：来源增删改查、通道全输出默认、完整配置读写、自定义场景全链路。
"""
import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

PASS = 0
FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  " + name)
    else:
        FAIL += 1
        print("  FAIL  " + name + ("  " + str(extra) if extra else ""))


# ---------------------------------------------------------------- A. 桌面端
MERGE_TABS = {
    "input_center": [("source", "① 来源池"), ("input", "② 采集配置"),
                     ("probe", "③ 本机探测")],
    "channel_center": [("channels", "① 通道列表"), ("onecfg", "② 单通道设置"),
                       ("topo", "③ 级联拓扑")],
    "output_center": [("output", "① 输出分发（全选）"), ("encode", "② 编码画质"),
                      ("address", "③ 地址与格式")],
}
SINGLE = ["overview", "matrix", "wizard", "settings", "logs"]
ALL_PAGES = [p for tabs in MERGE_TABS.values() for p, _ in tabs] + SINGLE
CAP_LABELS = {
    "overview": "总览大屏", "source": "来源中心", "input": "输入采集",
    "probe": "自动探测", "channels": "通道控制", "onecfg": "单通道设置",
    "topo": "级联拓扑", "matrix": "转发矩阵", "output": "输出分发",
    "encode": "编码画质", "address": "地址与格式", "wizard": "场景向导",
    "settings": "系统设置", "logs": "日志事件",
}
# 每个功能页的特征按钮/控件文字（用于确认页面内容确实被渲染）
FEATURE = {
    "source": "＋ 新增来源", "input": "★ 一键直选为通道源",
    "channels": "＋ 新建通道", "onecfg": "立即保存",
    "output": "立即保存", "encode": "立即保存", "address": "复制地址簿",
    "wizard": "用此模板新建通道", "settings": "立即保存",
    "logs": "刷新事件", "matrix": "刷新矩阵", "topo": "刷新拓扑",
    "probe": "开始探测", "overview": "总览大屏",
}


def test_desktop():
    print("\n[A] 桌面端 14 个原功能页可达性")
    import tkinter as tk
    from tkinter import ttk
    import console_v7 as C

    result = {}

    def walk(root, pred):
        out = []
        def rec(w):
            try:
                if pred(w):
                    out.append(w)
            except Exception:
                pass
            for c in w.winfo_children():
                rec(c)
        rec(root)
        return out

    def buttons(root, text):
        return walk(root, lambda w: isinstance(w, (tk.Button, ttk.Button))
                    and str(w.cget("text")).strip() == text)

    def fake_mainloop(self=None, *a, **k):
        def pump(sec=0.05):
            end = time.time() + sec
            while time.time() < end:
                try:
                    self.update_idletasks()
                    self.update()
                except Exception:
                    pass
                time.sleep(0.005)
        try:
            pump(0.25)
            # v7.5：自制选项卡（不再用 ttk.Notebook 重父化，避免内容不绘制）
            page_frames = {w._page_key: w for w in walk(
                self, lambda w: isinstance(w, tk.Frame) and hasattr(w, "_page_key"))}
            check("桌面：14 个页面 Frame 均已创建",
                  set(ALL_PAGES) <= set(page_frames),
                  sorted(set(ALL_PAGES) - set(page_frames)))
            tab_labels = [lab for ts in MERGE_TABS.values() for _p, lab in ts]
            check("桌面：9 个合并选项卡按钮存在",
                  all(buttons(self, lab) for lab in tab_labels),
                  [lab for lab in tab_labels if not buttons(self, lab)])
            check("桌面：未使用会导致内容空白的 Notebook",
                  not walk(self, lambda w: isinstance(w, ttk.Notebook)))
            # 全部功能直达按钮必须齐全
            missing_caps = [lab for lab in CAP_LABELS.values() if not buttons(self, lab)]
            check("桌面：14 个功能直达按钮齐全", not missing_caps, missing_caps)
            for pg in ALL_PAGES:
                lab = CAP_LABELS.get(pg)
                bs = buttons(self, lab) if lab else []
                if not bs:
                    check("桌面：%s 直达按钮" % pg, False, "未找到 " + str(lab))
                    continue
                bs[-1].invoke()          # 取最后一个（直达条里的小按钮）
                pump(0.08)
                fr = page_frames.get(pg)
                ok = bool(fr) and bool(fr.winfo_viewable()) and fr.winfo_width() > 100
                # 内容必须真的渲染出来（至少有一个可见子控件），而不只是 Frame 存在
                if ok:
                    kids = [c for c in fr.winfo_children() if c.winfo_viewable()]
                    ok = bool(kids)
                check("桌面：%s（%s）可达且内容已渲染" % (pg, lab), ok)
            # 关键控件必须在可见页面上
            for pg, feat in (("source", "＋ 新增来源"), ("input", "★ 一键直选为通道源")):
                buttons(self, CAP_LABELS[pg])[-1].invoke()
                pump(0.08)
                fs = [b for b in buttons(self, feat) if b.winfo_viewable()]
                check("桌面：%s 特征控件「%s」可见" % (pg, feat), bool(fs))
        except Exception as e:
            import traceback
            result["fatal"] = "%s:%s" % (type(e).__name__, e)
            result["tb"] = traceback.format_exc()[-900:]
        finally:
            try:
                self.destroy()
            except Exception:
                pass

    tk.Tk.mainloop = fake_mainloop
    try:
        C.run_gui()
    except Exception as e:
        import traceback
        result["run_err"] = "%s:%s" % (type(e).__name__, e)
        result["tb"] = traceback.format_exc()[-900:]
    if result.get("fatal") or result.get("run_err"):
        check("桌面：GUI 无致命异常", False, result.get("fatal") or result.get("run_err"))
        print(result.get("tb", ""))
    else:
        check("桌面：GUI 无致命异常", True)
    check("桌面：14 个功能页全部纳入测试", len(ALL_PAGES) == 14, len(ALL_PAGES))


# ---------------------------------------------------------------- B. WEB
def test_web():
    print("\n[B] WEB 端功能面板覆盖与脚本完整性")
    p = os.path.join(BASE, "web_dashboard.html")
    s = io.open(p, encoding="utf-8").read()
    short = [l for l in s.splitlines() if len(l) < 5000]
    body = "\n".join(short)

    secs = sorted(set(re.findall(r'id="sec-([\w-]+)"', body)))
    check("WEB：10 个功能面板存在", len(secs) == 10, secs)
    m = re.search(r'const VIEWS=\{(.*?)\};', body, re.S)
    check("WEB：VIEWS 合并映射存在", bool(m))
    covered = set(re.findall(r"'([\w-]+)'", m.group(1))) if m else set()
    direct = set(re.findall(r'data-sec="([\w-]+)"', body))
    check("WEB：所有面板都有入口（合并视图或功能直达）",
          not (set(secs) - covered - direct),
          sorted(set(secs) - covered - direct))
    check("WEB：功能直达按钮覆盖全部 10 个面板",
          set(secs) <= direct, sorted(set(secs) - direct))
    # 合并入口默认落在用户最常用的面板
    check("WEB：输入中心默认显示来源中心（含＋新增来源）",
          bool(re.search(r"in:\s*\['src'", body)))
    check("WEB：新增来源按钮存在", 'onclick="srcNew()"' in body)
    check("WEB：新增来源提交调用 addSource", "api('addSource',p)" in body)
    # 函数 / ID 完整性
    ids = set(re.findall(r'\bid\s*=\s*"([^"]+)"', body))
    refs = set(re.findall(r"\$\('([A-Za-z_][\w-]*)'\)", body))
    check("WEB：JS 引用的控件 ID 全部存在", not (refs - ids), sorted(refs - ids))
    calls = set(re.findall(r'on(?:click|change|input|submit)\s*=\s*"([A-Za-z_$][\w$]*)\s*\(', body))
    defs = set(re.findall(r'(?:function|async\s+function)\s+([A-Za-z_$][\w$]*)\s*\(', body))
    builtin = {'alert', 'confirm', 'this', 'if'}
    check("WEB：所有按钮回调函数都有定义", not (calls - defs - builtin),
          sorted(calls - defs - builtin))
    for fn in ("renderSubtabs", "showSub", "loadSec", "tab", "srcSubmit",
               "srcNew", "loadSources", "saveCustomScene", "delCustomScene"):
        check("WEB：函数 %s 已定义" % fn, fn in defs)
    check("WEB：页内功能选项卡容器存在", 'id="subtabs"' in body)
    check("WEB：输出默认全模式", "multicast,unicast,flv,hls,rtmp,srt,ndi,record" in s)


# ---------------------------------------------------------------- C. 后端
def test_backend():
    print("\n[C] 后端功能链路（来源 / 通道 / 自定义场景）")
    import zlm_server as Z
    port = 8095
    srv = Z.MediaServer(http_port=port, on_log=lambda x: None)
    srv.start_http()

    def api(name, params=None):
        url = "http://127.0.0.1:%d/index/api/%s" % (port, name)
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return json.loads(urllib.request.urlopen(url, timeout=10).read())

    try:
        # 默认输出全模式
        d = srv.default_channel(1)
        check("后端：新通道默认 8 种输出全选", len(d["outputs"]) == 8, d["outputs"])
        # 来源全链路
        r = api("addSource", {"name": "_cap_test", "type": "test",
                              "cfg": json.dumps({"source": "test"})})
        check("后端：addSource 可用", r.get("code") == 0, r)
        sid = (r.get("data") or {}).get("id", "")
        check("后端：getSourceList 含新增来源",
              any(x.get("id") == sid for x in api("getSourceList")["data"]))
        check("后端：getSourceInfo 可用",
              api("getSourceInfo", {"id": sid}).get("code") == 0)
        check("后端：updateSource 可用",
              api("updateSource", {"id": sid, "name": "_cap_test2"}).get("code") == 0)
        check("后端：probeSource 可用",
              api("probeSource", {"id": sid}).get("code") == 0)
        check("后端：delSource 可用",
              api("delSource", {"id": sid}).get("code") == 0)
        # 通道完整配置读写
        r = api("addChannel", {"app": "live", "stream": "_cap_ch",
                               "source": "test",
                               "outputs": "multicast,unicast,flv,hls,rtmp,srt,ndi,record"})
        check("后端：addChannel 可用", r.get("code") == 0, r)
        key = "live/_cap_ch"
        r = api("getChannelConfig", {"key": key})
        check("后端：getChannelConfig 返回完整 cfg",
              r.get("code") == 0 and "outputs" in (r.get("data") or {}), r)
        r = api("setChannelConfig", {"key": key, "vdevice": "HDMI Capture",
                                     "screen_region": "0,0,1280,720"})
        check("后端：setChannelConfig 白名单含采集卡/框选字段",
              r.get("code") == 0, r)
        got = api("getChannelConfig", {"key": key}).get("data", {})
        check("后端：采集卡字段写入生效", got.get("vdevice") == "HDMI Capture", got.get("vdevice"))
        check("后端：屏幕框选字段写入生效",
              got.get("screen_region") == "0,0,1280,720", got.get("screen_region"))
        api("delChannel", {"key": key})
        # 自定义场景全链路
        r = api("saveCustomScene", {"id": "custom_cap", "name": "能力测试场景",
                                    "desc": "回归测试",
                                    "cfg": json.dumps({"source": "test",
                                                       "outputs": ["multicast", "flv"],
                                                       "width": 640})})
        check("后端：saveCustomScene 可用", r.get("code") == 0, r)
        check("后端：getCustomScenes 含新场景",
              any(x.get("id") == "custom_cap" for x in api("getCustomScenes")["data"]))
        sc = api("getScenes")["data"]
        check("后端：getScenes 合并自定义场景",
              any(x.get("id") == "custom_cap" for x in sc["scenes"]))
        r = api("delCustomScene", {"id": "custom_cap"})
        check("后端：delCustomScene 可用", r.get("code") == 0, r)
        # API 清单
        lst = api("getApiList")["data"]
        flat = json.dumps(lst, ensure_ascii=False)
        for n in ("addSource", "getChannelConfig", "saveCustomScene",
                  "delCustomScene", "getCustomScenes"):
            check("后端：API 清单含 " + n, n in flat)
    finally:
        srv.stop_http()


def main():
    print("=" * 76)
    print("AI-VOX3 MediaServer v7.5 —— 功能可达性回归测试")
    print("=" * 76)
    test_desktop()
    test_web()
    test_backend()
    print("\n" + "=" * 76)
    print("结果：PASS=%d  FAIL=%d" % (PASS, FAIL))
    print("=" * 76)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
