#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
route_matrix.py —— v7 转发矩阵（来源 × 通道 多对多路由）

边 Route: {src, channel, role(primary|backup), active(bool)}
不变式：同一 channel 至多一条 role=primary 且 active=True 的边。
  · bind primary：已有 primary 自动降级为 backup
  · set_active / failover：切换 active 源，并同步写回通道 cfg(active_source / sources)，
    使 MediaChannel._input_args 能据 cfg["active_source"] 选中对应 Source
  · matrix() / topology()：供 UI 画「来源 → 通道 → 输出」三段图
线程安全：RLock
"""
import threading
from collections import OrderedDict


def _edge(src, channel, role, active):
    return {"src": src, "channel": channel, "role": role, "active": bool(active)}


class RouteMatrix:
    def __init__(self, server=None):
        self._server = server
        self._edges = []                 # list[dict]
        self._lock = threading.RLock()

    # ---------------------------------------------------------------- cfg 同步
    def _channel(self, key):
        srv = self._server
        if srv is not None and hasattr(srv, "channel_by_key"):
            try:
                return srv.channel_by_key(key)
            except Exception:
                return None
        return None

    def _sync_cfg(self, channel):
        """把矩阵真相写回通道 cfg：sources(主源在前) 与 active_source。"""
        ch = self._channel(channel)
        if ch is None:
            return
        edges = [e for e in self._edges if e["channel"] == channel]
        prim = [e for e in edges if e["role"] == "primary"]
        active = [e for e in edges if e.get("active")]
        ordered = []
        for e in active + prim:
            if e["src"] not in ordered:
                ordered.append(e["src"])
        for e in edges:
            if e["src"] not in ordered:
                ordered.append(e["src"])
        try:
            ch.cfg["sources"] = ordered
            a = active[0]["src"] if active else (
                prim[0]["src"] if prim else (ordered[0] if ordered else ""))
            ch.cfg["active_source"] = a
        except Exception:
            pass

    def _ensure_single_active(self, channel):
        """修正不变式：该 channel 至多一个 active primary，且 active 边必为 primary。"""
        edges = [e for e in self._edges if e["channel"] == channel]
        active = [e for e in edges if e.get("active")]
        if len(active) > 1:
            for e in active[1:]:
                e["active"] = False
                e["role"] = "backup"
        for e in active[:1]:
            e["role"] = "primary"

    # ---------------------------------------------------------------- 绑定 / 解绑
    def bind(self, src, channel, role="primary"):
        src, channel = str(src), str(channel)
        role = "backup" if str(role).lower() in ("backup", "secondary", "b") else "primary"
        with self._lock:
            existing = next((e for e in self._edges
                             if e["src"] == src and e["channel"] == channel), None)
            if role == "primary":
                # bind primary 时，已有 primary（其它 src）自动降级为 backup
                for e in self._edges:
                    if e["channel"] == channel and e["role"] == "primary" and e["src"] != src:
                        e["role"] = "backup"
                        e["active"] = False
                if existing:
                    existing["role"] = "primary"
                    existing["active"] = True
                    edge = existing
                else:
                    edge = _edge(src, channel, "primary", True)
                    self._edges.append(edge)
            else:
                if existing:
                    existing["role"] = "backup"
                    existing["active"] = False
                    edge = existing
                else:
                    edge = _edge(src, channel, "backup", False)
                    self._edges.append(edge)
            self._ensure_single_active(channel)
            self._sync_cfg(channel)
            return dict(edge)

    def unbind(self, src, channel):
        src, channel = str(src), str(channel)
        with self._lock:
            before = len(self._edges)
            self._edges = [e for e in self._edges
                           if not (e["src"] == src and e["channel"] == channel)]
            removed = len(self._edges) != before
            if removed:
                # 若删掉的正是 active 源，把剩下的第一条提升为 active primary
                if not any(e["channel"] == channel and e.get("active") for e in self._edges):
                    nxt = next((e for e in self._edges if e["channel"] == channel), None)
                    if nxt:
                        nxt["role"] = "primary"
                        nxt["active"] = True
                self._sync_cfg(channel)
            return removed

    def set_active(self, channel, src):
        """把指定来源设为本通道 active primary；未绑定则自动按 primary 绑定。返回 active_source。"""
        channel, src = str(channel), str(src)
        with self._lock:
            if not any(e["src"] == src and e["channel"] == channel for e in self._edges):
                self._edges.append(_edge(src, channel, "primary", True))
            for e in self._edges:
                if e["channel"] == channel:
                    if e["src"] == src:
                        e["role"] = "primary"
                        e["active"] = True
                    else:
                        if e["role"] == "primary":
                            e["role"] = "backup"
                        e["active"] = False
            self._ensure_single_active(channel)
            self._sync_cfg(channel)
            return src

    def failover(self, channel):
        """主源掉线时把下一个备源提升为 active，返回新 active_source（无可切返回 None）。"""
        channel = str(channel)
        with self._lock:
            edges = [e for e in self._edges if e["channel"] == channel]
            if not edges:
                return None
            cur = next((e for e in edges if e.get("active")), None)
            candidates = [e for e in edges if e is not cur]
            if not candidates:
                return None
            nxt = candidates[0]
            if cur:
                cur["role"] = "backup"
                cur["active"] = False
            nxt["role"] = "primary"
            nxt["active"] = True
            self._sync_cfg(channel)
            return nxt["src"]

    def remove_source_edges(self, src):
        """删除来源时清理其全部绑定边（del_source 用），并修正受影响通道。"""
        src = str(src)
        with self._lock:
            touched = {e["channel"] for e in self._edges if e["src"] == src}
            self._edges = [e for e in self._edges if e["src"] != src]
            for ch in touched:
                if not any(e["channel"] == ch and e.get("active") for e in self._edges):
                    nxt = next((e for e in self._edges if e["channel"] == ch), None)
                    if nxt:
                        nxt["role"] = "primary"
                        nxt["active"] = True
                self._sync_cfg(ch)
            return len(touched) > 0

    # ---------------------------------------------------------------- 查询
    def edges_for_channel(self, channel):
        channel = str(channel)
        with self._lock:
            return [dict(e) for e in self._edges if e["channel"] == channel]

    def channels_for_source(self, src):
        src = str(src)
        with self._lock:
            seen = []
            for e in self._edges:
                if e["src"] == src and e["channel"] not in seen:
                    seen.append(e["channel"])
            return seen

    def matrix(self):
        """{sources, channels, edges, outputs[{channel,outputs}]}，供 UI 矩阵页使用。"""
        with self._lock:
            edges = [dict(e) for e in self._edges]
        srv = self._server
        sources = []
        if srv is not None and getattr(srv, "sources", None) is not None:
            try:
                sources = srv.sources.to_list()
            except Exception:
                sources = []
        channels = []
        cfgmap = {}
        if srv is not None and getattr(srv, "channels", None) is not None:
            try:
                for ch in srv.channels:
                    key = "%s/%s" % (ch.cfg.get("app", "live"), ch.cfg.get("stream", "?"))
                    if key not in channels:
                        channels.append(key)
                    cfgmap[key] = ch.cfg
            except Exception:
                pass
        for e in edges:
            if e["channel"] not in channels:
                channels.append(e["channel"])
        outputs = [{"channel": k, "outputs": list((cfgmap.get(k, {}) or {}).get("outputs", []) or [])}
                   for k in channels]
        return {"sources": sources, "channels": channels,
                "edges": edges, "outputs": outputs}

    def topology(self):
        """{nodes, links}：来源节点 → 通道节点 → 输出节点 三段图，供 UI 画线。"""
        m = self.matrix()
        nodes, links = [], []
        seen = set()

        def add_node(nid, label, kind, extra=None):
            if nid in seen:
                return
            seen.add(nid)
            d = {"id": nid, "label": label, "kind": kind}
            if extra:
                d.update(extra)
            nodes.append(d)

        for s in m["sources"]:
            add_node("src:" + s["id"], s.get("name") or s["id"], "source",
                     {"type": s.get("type"), "health": s.get("health")})
        for key in m["channels"]:
            add_node("ch:" + key, key, "channel")
        for e in m["edges"]:
            links.append({"source": "src:" + e["src"], "target": "ch:" + e["channel"],
                          "kind": "source->channel", "role": e["role"],
                          "active": bool(e["active"])})
        for o in m["outputs"]:
            key = o["channel"]
            for proto in o["outputs"]:
                oid = "out:%s:%s" % (key, proto)
                add_node(oid, "%s · %s" % (key, proto), "output", {"protocol": proto})
                links.append({"source": "ch:" + key, "target": oid,
                              "kind": "channel->output", "active": True})
        return {"nodes": nodes, "links": links}

    # ---------------------------------------------------------------- 持久化
    def load(self, items):
        items = list(items or [])
        edges = []
        for raw in items:
            if not isinstance(raw, dict):
                continue
            src = str(raw.get("src") or "").strip()
            channel = str(raw.get("channel") or "").strip()
            if not src or not channel:
                continue
            role = "backup" if str(raw.get("role", "primary")).lower() == "backup" else "primary"
            edges.append(_edge(src, channel, role, bool(raw.get("active", False))))
        with self._lock:
            self._edges = edges
            for ch in {e["channel"] for e in edges}:
                self._ensure_single_active(ch)
        return len(self._edges)

    def dump(self):
        with self._lock:
            return [dict(e) for e in self._edges]
