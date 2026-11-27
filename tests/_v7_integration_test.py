#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v7 集成验收（team-lead 专用）。真实启动服务器，逐项验证契约第7节。"""
import os, sys, time, json, socket, struct, urllib.request, urllib.parse, traceback

BASE = r"C:/Users/Administrator/WorkBuddy/2026-11-16-21-04-11/win_mcast_tx"
sys.path.insert(0, BASE)
os.chdir(BASE)

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  [OK] " if cond else "  [FAIL] ") + name + ("  " + str(detail) if detail else ""))


def main():
    import zlm_server as Z
    logs = []
    srv = Z.MediaServer(http_port=8092, on_log=lambda s: logs.append(s))
    srv.start_http()

    def api(n, p=None, port=8092):
        u = "http://127.0.0.1:%d/index/api/%s" % (port, n)
        if p:
            u += "?" + urllib.parse.urlencode(p)
        return json.loads(urllib.request.urlopen(u, timeout=15).read())

    print("\n=== 1. 版本与 API 清单 ===")
    v = api("version")["data"]
    check("VERSION=7.0.0", str(v.get("version", "")).startswith("7."), v.get("version"))
    names = api("getApiList")["data"]
    flat = " ".join(map(str, names))
    need = ["getSourceList", "addSource", "delSource", "probeSource", "probeAllSources",
            "getRouteMatrix", "bindSource", "unbindSource", "setActiveSource",
            "getTopology", "getFormatMatrix", "getRelayChains", "failoverChannel",
            "getSourceInfo", "updateSource"]
    for n in need:
        check("API " + n, n in flat)

    print("\n=== 2. 来源池 ===")
    src_ids = []
    for nm, typ in [("测试源A", "test"), ("测试源B", "test"), ("备用拉流", "url")]:
        r = api("addSource", {"name": nm, "type": typ,
                              "url": "" if typ == "test" else "udp://@239.1.1.1:1234",
                              "cfg": json.dumps({"source": typ, "url": "" if typ == "test" else "udp://@239.1.1.1:1234"})})
        check("addSource " + nm, r.get("code") == 0, r)
        if r.get("code") == 0:
            src_ids.append(r["data"]["id"] if isinstance(r["data"], dict) else r["data"])
    sl = api("getSourceList")["data"]
    check("getSourceList 数量", len(sl) >= 3, len(sl))
    check("来源字段完整", all(k in (sl[0] if sl else {}) for k in
                        ["id", "name", "type", "health", "enabled"]), list(sl[0].keys()) if sl else "empty")
    hp = api("probeSource", {"id": src_ids[0]})["data"] if src_ids else {}
    check("probeSource 返回 health", "health" in hp, hp)
    pa = api("probeAllSources")["data"]
    check("probeAllSources", isinstance(pa, list) and len(pa) >= 3, len(pa) if isinstance(pa, list) else pa)

    print("\n=== 3. 通道 + 矩阵 + 主备 ===")
    c1 = srv.default_channel(1)
    c1.update(source="test", outputs=["multicast", "flv"], width=320, height=240,
              fps=15, vbitrate=400, group="239.255.47.101", port=6201,
              seconds=0, realtime=True)
    c2 = srv.default_channel(2)
    c2.update(source="test", outputs=["multicast", "flv"], width=320, height=240,
              fps=15, vbitrate=400, group="239.255.47.102", port=6202,
              seconds=0, realtime=True)
    ok1, e1 = srv.add_channel(c1, auto_start=True)
    ok2, e2 = srv.add_channel(c2, auto_start=True)
    check("两通道启动", ok1 and ok2, (e1, e2))
    for sid in src_ids[:2]:
        r = api("bindSource", {"src": sid, "channel": "live/ch1", "role": "primary" if sid == src_ids[0] else "backup"})
        check("bindSource " + sid, r.get("code") == 0, r.get("msg", ""))
    r = api("bindSource", {"src": src_ids[0], "channel": "live/ch2", "role": "primary"})
    check("一路来源扇出到 ch2", r.get("code") == 0)
    mx = api("getRouteMatrix")["data"]
    check("矩阵含 edges", isinstance(mx.get("edges"), list) and len(mx["edges"]) >= 3, len(mx.get("edges", [])))
    check("矩阵含 sources/channels/outputs", all(k in mx for k in ["sources", "channels", "outputs"]))
    topo = api("getTopology")["data"]
    check("拓扑 nodes/links", "nodes" in topo and "links" in topo,
          "%d nodes %d links" % (len(topo.get("nodes", [])), len(topo.get("links", []))))
    fo = api("failoverChannel", {"channel": "live/ch1"})["data"]
    check("failover 切换", bool(fo.get("active_source", "")), fo)
    sa = api("setActiveSource", {"channel": "live/ch1", "src": src_ids[0]})
    check("setActiveSource", sa.get("code") == 0)
    ub = api("unbindSource", {"src": src_ids[1], "channel": "live/ch1"})
    check("unbindSource", ub.get("code") == 0)

    print("\n=== 4. 格式矩阵与场景 ===")
    fm = api("getFormatMatrix")["data"]
    cells = fm.get("cells", [])
    check("格式矩阵 >=48 格", len(cells) >= 48, len(cells))
    supports = set(c.get("support") for c in cells)
    check("support 有区分度", len(supports) >= 2, sorted(supports))
    check("每格有 note", all(c.get("note") for c in cells))
    sc = api("getScenes")["data"]
    scene_ids = " ".join(str(s.get("id", "")) for s in sc.get("scenes", []))
    check("v7 场景存在", all(x in scene_ids for x in ["multi_source_backup", "fanout", "relay_chain"]), scene_ids[:120])
    rc = api("getRelayChains")
    check("getRelayChains", rc.get("code") == 0)

    print("\n=== 4b. v7.4：输出全模式 + 自定义场景 ===")
    dc = srv.default_channel(9)
    check("默认输出全模式(8)", set(dc.get("outputs", [])) ==
          {"multicast", "unicast", "flv", "hls", "rtmp", "srt", "ndi", "record"}, dc.get("outputs"))
    r = api("saveCustomScene", {"id": "custom_it", "name": "验收自定义", "desc": "test",
                                "cfg": json.dumps({"source": "test", "outputs": ["flv", "hls"], "width": 640})})
    check("saveCustomScene", r.get("code") == 0, r.get("msg", ""))
    check("getCustomScenes", any(x.get("id") == "custom_it" for x in api("getCustomScenes")["data"]))
    sc2 = api("getScenes")["data"]
    check("getScenes 含自定义", any(x.get("id") == "custom_it" for x in sc2.get("scenes", [])))
    check("getScenes 含自定义分类", "自定义" in sc2.get("categories", []))
    ap = api("applyScene", {"scene": "custom_it", "key": "live/ch1"})
    check("applyScene 自定义", ap.get("code") == 0, ap.get("msg", ""))
    r = api("delCustomScene", {"id": "custom_it"})
    check("delCustomScene", r.get("code") == 0)
    check("getChannelConfig", api("getChannelConfig", {"key": "live/ch1"}).get("code") == 0)

    print("\n=== 5. 旧配置兼容（硬验收）===")
    old = {"app": "live", "stream": "legacy", "source": "test", "outputs": ["flv"],
           "ffmpeg": c1["ffmpeg"], "width": 320, "height": 240, "fps": 15,
           "vbitrate": 400, "group": "239.255.47.109", "port": 6209,
           "unicast": "", "iface": "", "ttl": 1, "seconds": 0, "realtime": True,
           "vcodec": "libx264", "ndi_name": "X", "hls_root": ""}
    ok3, e3 = srv.add_channel(old, auto_start=True)
    check("旧配置(无sources)可启动", ok3, e3)

    print("\n=== 6. 真实发流：2 通道并发 ===")
    time.sleep(4)
    cl = api("getChannelList")["data"]
    running = [c for c in cl if c.get("running")]
    check("并发运行通道 >=2", len(running) >= 2, len(running))
    for c in cl[:3]:
        st = c.get("stats", {})
        print("     %s state=%s packets=%s" % (c.get("key"), c.get("state"), st.get("packets")))

    print("\n=== 7. 组播真实收包 + HTTP-FLV 拉流 ===")
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("", 6201))
        mreq = struct.pack("=4s4s", socket.inet_aton("239.255.47.101"), socket.inet_aton("0.0.0.0"))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        s.settimeout(6)
        d = s.recv(2048)
        check("组播收 1316B TS 同步0x47", len(d) == 1316 and d[0] == 0x47, len(d))
    except Exception as e:
        check("组播收包", False, type(e).__name__ + ":" + str(e))
    finally:
        s.close()
    try:
        r = urllib.request.urlopen("http://127.0.0.1:8092/live/ch1.flv", timeout=8)
        head = r.read(3)
        total = len(head)
        t0 = time.time()
        while time.time() - t0 < 2:
            b = r.read(65536)
            if not b:
                break
            total += len(b)
        r.close()
        check("HTTP-FLV 头 FLV 且有数据", head == b"FLV" and total > 1000, "%s %dB" % (head, total))
    except Exception as e:
        check("HTTP-FLV 拉流", False, type(e).__name__ + ":" + str(e))

    print("\n=== 8. 配置持久化含 sources/matrix ===")
    r = api("saveConfig")
    check("saveConfig", r.get("code") == 0)
    try:
        d = json.load(open(srv.store.path, encoding="utf-8"))
        check("配置含 sources", "sources" in d, list(d.keys()))
        check("配置含 matrix", "matrix" in d)
    except Exception as e:
        check("读取配置", False, e)

    print("\n=== 9. WEB 页面新页 ===")
    try:
        html = urllib.request.urlopen("http://127.0.0.1:8092/index/", timeout=6).read().decode("utf-8", "replace")
        for k in ["来源中心", "转发矩阵", "级联拓扑", "getSourceList", "getRouteMatrix", "getTopology"]:
            check("WEB 含 " + k, k in html)
        check("WEB 保留旧页", all(k in html for k in ["通道控制", "总览大屏"]))
    except Exception as e:
        check("WEB 页面", False, e)

    srv.stop_all()
    srv.stop_http()
    print("\n=== 汇总 ===")
    print("PASS=%d FAIL=%d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项:")
        for f in FAIL:
            print("  - " + f)
    print("日志尾:")
    for l in logs[-8:]:
        print("  " + l)
    return 1 if FAIL else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
