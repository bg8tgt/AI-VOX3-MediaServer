# UI_API_GUIDE.md —— console_lite.py 后端 API 速查（以源码为准）

> 审计对象：`win_mcast_tx` v7 引擎（`VERSION = "7.0.0"`，见 `zlm_server.py:50`）。
> 本指南只描述**内部 Python API**（`console_lite.py` 直接 `import` 调用），所有签名/字段/默认值均来自源码，行号为审计时的实际位置。
> 与 `V7_CONTRACT.md` 不一致之处集中在文末第 8 节，务必阅读。

---

## 1. MediaServer 实例化与 HTTP 启停（最小正确片段）

源码位置：`zlm_server.py:1910`（类）、`zlm_server.py:1938`（`__init__`）、`zlm_server.py:2192`（`start_http`）、`zlm_server.py:2212`（`stop_http`）。

```python
from zlm_server import MediaServer

srv = MediaServer(http_port=8090)   # __init__(http_port=8080, on_log=None,
                                    #         on_event=None, hook_post_url="", hls_root=None)
ok = srv.start_http()               # -> bool；绑定 0.0.0.0:http_port，同时启动 discovery
                                    #    True  = REST API + 拉流端口就绪
                                    #    False = 端口占用（已写日志）
# ... 业务 ...
srv.stop_http()                     # -> None；停 discovery 再关 HTTP 服务，幂等
```

关键事实：

- `__init__` 里已经自动创建好 `self.sources`（`SourcePool`）、`self.matrix`（`RouteMatrix`）、`self.store`（`profiles.ConfigStore`）、`self.profile_lib`、`self.discovery`。UI **不要**自己 new 这些对象。
- `__init__` 会起一个后台 history 线程（`_history_loop`，每秒采一次带宽），无需 UI 干预。
- `start_http()` 成功时同时触发 `on_server_start` hook，并启动局域网发现服务（`self.discovery.start()`）；`stop_http()` 会先停发现服务。
- 管理页地址：`http://127.0.0.1:<http_port>/index/`（`zlm_server.py:2203`）。
- 真实默认端口：`default_channel` 的 `unicast` 从 6101 起、组播从 6001 起；主 HTTP 端口若走配置恢复，以 `ConfigStore` 里的 `http_port` 为准（`load_state()`，`zlm_server.py:1995`）。

---

## 2. `default_channel()` 与"组播+单播输出"相关字段

源码位置：`zlm_server.py:2106`，签名 `default_channel(self, index=1, ffmpeg="") -> dict`。
返回值是**普通 dict**，可直接传给 `add_channel()`。

与组播/单播直接相关的字段及默认值（`index=1` 时）：

| 字段 | 默认值（`index=1`） | 说明 |
| --- | --- | --- |
| `group` | `"239.255.43.101"` | 组播组地址，公式 `"239.255.%d.%d" % (43, 100+index)` |
| `port` | `6001` | UDP 基础端口，公式 `6000 + index` |
| `unicast` | `"127.0.0.1:6101"` | 单播目标，公式 `"127.0.0.1:%d" % (6100+index)`；可逗号分隔多个 `IP:端口` |
| `iface` | `auto_iface_ip()` 的返回 | 发送网卡 IP（`av_server.py:93`，UDP socket 连 8.8.8.8 取本机出口 IP；失败返回 `"0.0.0.0"`） |
| `ttl` | `1` | 组播 TTL |
| `outputs` | `list(profiles.ALL_OUTPUTS)` = 8 种全选 | 见下 |

`outputs` 列表里的**准确字符串**（`profiles.py:130`，`ALL_OUTPUTS`）：

```python
ALL_OUTPUTS = ["multicast", "unicast", "flv", "hls", "rtmp", "srt", "ndi", "record"]
```

- 组播 = `"multicast"`，单播 = `"unicast"`，全小写英文，没有 `"组播"`/`"mcast"` 等别名。
- 引擎在 `_setup_sinks()`（`zlm_server.py:1030`）里只认这些字符串；额外兼容历史别名 `"both"`（同时开组播+单播），但新 UI 不要用。
- `rtmp` / `srt` 输出还要求 cfg 里分别填了 `rtmp_url` / `srt_url` 才会真正启动（`zlm_server.py:1069`），否则即使勾选也不出流。

端口错开约定：`profiles.apply_scene()`（`profiles.py:159`）对 `group`/`port`/`unicast`/`ndi_name` 也采用相同公式，UI 新建第二路通道时把 `index` 设为不同值即可自动错开。

---

## 3. 新增 capture / screen / test 来源的准确代码

来源实体是 dict，字段定义见 `sources.py:51`（`_default_source`）与 `sources.py:92`（`add`）。
统一入口推荐用 `srv.add_source(cfg)`（会触发 hook + 防抖保存），返回 **`(id, err)` 二元组**：

```python
sid, err = srv.add_source({...})   # zlm_server.py:2033
# sid = "src_1" / "src_2" ... 自动分配；err 非空表示失败（sid 为 ""）
# 等价底层：srv.sources.add(cfg)  sources.py:92
```

`cfg`（即传给 `add` 的字典）字段：`name, type, format, url, device, cfg( dict 或 JSON 字符串 ), tags( list 或逗号串 ), enabled`。
`type` 合法值（`sources.py:44`）：`test | capture | screen | camera | ndi | url | relay`。
`cfg` 子字典会由 `_source_to_cfg()`（`zlm_server.py:793`）合并进通道 cfg，最终由 `_input_args()`（`zlm_server.py:836`）决定 ffmpeg 输入参数。

### 3.1 本地采集（capture）

```python
sid, err = srv.add_source({
    "name": "HDMI 采集卡",
    "type": "capture",
    "format": "dshow",
    "device": "USB Video Device",     # 必须与 ffmpeg -dshow 枚举名完全一致
    "cfg": {
        "vdevice": "USB Video Device",  # 运行时真正读取的字段（见下方坑说明）
        "mic": "（无）",                  # 麦克风设备名；"（无）"则用 anullsrc 静音
    },
    "tags": ["采集"], "enabled": True,
})
```

必需字段：`device` 或 `cfg.vdevice`（`_input_args` 读 `vdevice` 优先、`camera` 兜底，见 `zlm_server.py:844`；`_source_to_cfg` 会把顶层 `device` 写入 `vdevice`，见 `zlm_server.py:806`）。设备名为空或 `"（无）"` 会在 `start()` 时抛 `RuntimeError("本机采集需选择摄像头/采集卡")`。枚举设备可用 `av_server.dshow_devices(ffmpeg_path)`（`av_server.py:104`）。

### 3.2 屏幕抓取（screen）

```python
sid, err = srv.add_source({
    "name": "屏幕-桌面",
    "type": "screen",
    "format": "gdigrab",
    "device": "",
    "cfg": {
        "screen_mode": "desktop",       # desktop | window | region
        "window_title": "",             # screen_mode == "window" 时必填
        "screen_region": "0,0,1280,720",# screen_mode == "region" 时必填，格式 x,y,w,h
        "screen_audio": "none",         # 系统音设备名；"none" 则用 anullsrc 静音
    },
    "tags": ["采集"], "enabled": True,
})
```

必需字段：`screen_mode`（`zlm_server.py:855`）。三种模式：`desktop` 全桌面；`window` 读 `window_title` 拼 `title=`；`region` 解析 `screen_region` 四个整数。音频可选项 `screen_audio`，填设备名才录音。

### 3.3 测试源（test）

```python
sid, err = srv.add_source({
    "name": "1kHz 测试源",
    "type": "test",
    "format": "lavfi",
    "cfg": {},                          # 可空；宽高/帧率走通道 cfg 的 width/height/fps
    "tags": ["验证"], "enabled": True,
})
```

`test` 不需要任何设备/地址；`_input_args` 用 `testsrc2` + `sine=frequency=1000`（`zlm_server.py:839`），探测恒为 `online`（`sources.py:319`）。宽高/帧率由**通道 cfg** 的 `width/height/fps` 决定（默认 1280x720@25），不是来源 cfg。

> 坑：`format` 字段在引擎里**只是显示标签**，`_input_args`/`_source_to_cfg` 完全不看它，真正决定输入命令的是 `type`（映射成 `source`）。UI 上改 `format` 不会改变出流行为。

---

## 4. 绑定来源到通道并启动的完整调用链

**强烈推荐顺序：`add_source` → `add_channel` → `bind` → `start`。**（原因见下方"坑"）

```python
import copy
from zlm_server import MediaServer
srv = MediaServer(http_port=8090)

# 1) 注册来源
sid_main, err = srv.add_source({"name": "测试主源", "type": "test", "format": "lavfi", "cfg": {}})
sid_bak,  err = srv.add_source({"name": "测试备源", "type": "test", "format": "lavfi", "cfg": {}})

# 2) 用默认模板造通道 cfg，并指定端口索引（第二路用 index=2 自动错开）
cfg = srv.default_channel(index=1)
cfg["name"] = "直播通道 1"

ok, why = srv.add_channel(cfg, auto_start=False)   # zlm_server.py:2134 -> (bool, err_str)
# ok=False 且 why 含 "stream already exists" 表示 app/stream 重复；不会抛异常

# 3) 绑定：primary 主源 / backup 备源（通道必须已存在，见坑）
srv.matrix.bind(sid_main, "live/ch1", "primary")  # route_matrix.py:73 -> dict(edge)
srv.matrix.bind(sid_bak,  "live/ch1", "backup")   # backup 自动 active=False

# 4) 启动（两种等价写法）
ch = srv.channel_by_key("live/ch1")               # zlm_server.py:2185
ch.start()                                        # -> bool；zlm_server.py:936
# 或 add_channel(cfg, auto_start=True) 一步到位（但那时要先 bind 再 start 的顺序需调整）
```

`bind` 的副作用（`route_matrix.py:38` `_sync_cfg`）：把真相写回通道.cfg —— `cfg["sources"]`（主源在前）和 `cfg["active_source"]`（当前 active 源）。`ch.start()` 时 `_resolve_input_cfg()`（`zlm_server.py:774`）据 `active_source` 找到来源并合成输入参数。

> **坑（必须遵守）**：`bind()` 只在通道**已经存在**时才会同步 `cfg["sources"]/["active_source"]`（`_sync_cfg` → `srv.channel_by_key`，找不到就 silently 跳过）。若在 `add_channel` 之前 `bind`，边会存进矩阵但通道 cfg 不会更新，随后 `start()` 会退回默认 `source="test"`。**所以必须先 add_channel 再 bind**。契约里"add_source → bind → ..."的罗列没有强调这个先后。

启动/停止批量接口：

- `srv.start_all()`（`zlm_server.py:2165`）：只启动 `enabled=True` 且未运行的通道，返回 `None`。
- `srv.stop_all()`（`zlm_server.py:2171`）：停全部通道，返回 `None`。
- `ch.restart()`（`zlm_server.py:1165`）：停后 sleep 0.3 再 start，返回 `bool`。
- `ch.del_channel(key)` 实际是 `srv.del_channel(key)`（`zlm_server.py:2152`）：返回 `bool`（找不到 key 返回 False）。
- 主备切换：`ch.set_active_source(id)`（`zlm_server.py:1194`）、`ch.failover()`（`zlm_server.py:1206`），运行中会自动 `restart()` 生效，均返回新的 `active_source` 字符串（失败返回 `None`）。

---

## 5. `dashboard()` 返回的 dict（顶部统计卡片数据源）

源码位置：`zlm_server.py:2246`，签名 `dashboard(self) -> OrderedDict`（有序字典，行为等同 dict）。
`dashboard()` 是 WEB 大屏与桌面端**共用同源**的统计接口；`statistic()`（`zlm_server.py:2234`）是它的简化接口，只给 5 个 key。

| key | 类型 | 含义 / 取值 |
| --- | --- | --- |
| `server` | `str` | 固定 `"AI-VOX3 MediaServer"` |
| `version` | `str` | `VERSION` = `"7.0.0"` |
| `uptime` | `int` | 服务器运行秒数（`time.time() - start_time`） |
| `ip` | `str` | `http_ip()`：本机出口 IP，失败 `"127.0.0.1"` |
| `streams_total` | `int` | 通道数 = `len(self.channels)` |
| `streams_running` | `int` | 运行中流数（来自 registry 各 `info()["running"]` 汇总） |
| `readers` | `int` | 当前观看者总数（各流 `totalReaderCount` 之和） |
| `bytes_speed` | `int` | 总带宽，字节/秒（各流 `bytesSpeed` 之和） |
| `bytes_speed_mbps` | `float` | 同上换算 Mbps（`speed*8/1048576`，保留 2 位） |
| `avg_readers` | `float` | 平均每通道观看者（`readers/len(channels)`，1 位；无通道为 0） |
| `hooks` | `int` | 近期 WebHook 事件数（`len(self.hook.history)`） |
| `protocols` | `list[tuple[str,int]]` | 8 类输出协议启用计数：`组播/单播/HTTP-FLV/HLS/RTMP/SRT/NDI/录制` |
| `sources` | `list[tuple[str,int]]` | 按通道 `cfg["source"]` 归类的来源计数 |
| `streams` | `list[dict]` | 每路流明细，见下表 |
| `history` | `list[tuple[float,int]]` | 最近 120 个 `(时间戳, 瞬时带宽)` 采样点，画速率曲线用 |
| `api` | `list[str]` | `API_LIST` 全部 API 路径 |
| `source_count` | `int` | 来源池实体总数（v7.1 新增） |
| `source_online` | `int` | 探测为 `online` 的来源数 |
| `matrix_edges` | `int` | 转发矩阵绑定边总数 |
| `matrix_primary` | `int` | primary 角色边数 |
| `matrix_backup` | `int` | backup 角色边数（= edges − primary） |
| `matrix_channels` | `int` | 矩阵涉及的通道数 |
| `relay_chains` | `int` | 级联链数量（实际回退为含 `relay_from` 的通道数，见第 8 节） |
| `lan` | `OrderedDict` | 局域网发现状态，见下表 |

`streams` 里每个 dict 的 key（`zlm_server.py:2281`）：
`key`(`"app/stream"`), `app`, `stream`, `running`(`bool`), `source`, `speed`(`int`), `readers`(`int`), `alive`(`int`, 存活秒数), `fps`(`int`), `resolution`(`str`, 如 `"1280x720"`)。

`lan` 的 key（`zlm_server.py:2317`）：
`enabled`(`bool`), `group`(`str`), `port`(`int`), `ip`(`str`), `http_port`(`int`), `peer_count`(`int`), `peers`(`list`), `channels`(`list`)。

`statistic()` 的 5 个 key（`zlm_server.py:2238`）：`streams`(`int`), `running`(`int`), `totalReaderCount`(`int`), `bytesSpeed`(`int`), `hooks`(`int`)。

> 建议：顶部卡片直接取 `dashboard()` 的 `streams_total / streams_running / readers / bytes_speed_mbps / source_count / source_online / matrix_edges`；列表用 `streams`，速率曲线用 `history`。**不要**自己遍历 `srv.channels` 拼这些数字——`dashboard()` 已经算好且与 WEB 同源。

---

## 6. `MediaChannel` 的 `stats` / `is_running` 及其他控制方法

源码位置：`MediaChannel` 类 `zlm_server.py:722`；`stats` `zlm_server.py:768`；`is_running` `zlm_server.py:1161`。

```python
ch = srv.channel_by_key("live/ch1")   # 或 srv.channels[i] / srv.channel_by_index(i)

d = ch.stats()      # -> dict {"mbps": float, "mb": float, "packets": int, "bytes": int}
                    # mbps 保留 3 位，mb = bytes/1048576 保留 2 位；线程安全读取
running = ch.is_running()   # -> bool；仅判断编码进程 proc 是否存在且 poll() is None
                            # 注意：不看 state 字符串！
```

`stats()` 的 4 个 key（`zlm_server.py:770`）：`mbps`(瞬时码率), `mb`(累计流量 MB), `packets`(累计 TS 包数), `bytes`(累计字节数)。
`control_info()`（`zlm_server.py:1246`）返回一个 `OrderedDict`，把通道状态一次性打包，适合做通道详情面板，含：`key, app, stream, name, scene, enabled, autostart, state, running, source, outputs, service_port, service_online, uptime, restart_count, last_error, stats, watchdog`。其中 `state` 是字符串 `idle/starting/running/stopping/error/retrying`（`zlm_server.py:738`）。

其他常用方法（签名均来自源码）：

| 方法 | 位置 | 签名 / 返回 |
| --- | --- | --- |
| `start` | `zlm_server.py:936` | `start() -> bool`，已在运行返回 True；禁用返回 False |
| `stop` | `zlm_server.py:1139` | `stop(manual=True) -> None` |
| `restart` | `zlm_server.py:1165` | `restart() -> bool` |
| `set_cfg` | `zlm_server.py:1234` | `set_cfg(patch, apply_now=False) -> True`；`apply_now=True` 且运行中则自动重启 |
| `set_active_source` | `zlm_server.py:1194` | `set_active_source(id) -> str|None` |
| `failover` | `zlm_server.py:1206` | `failover() -> str|None` |
| `set_enabled` | `zlm_server.py:1220` | `set_enabled(on) -> bool` |
| `set_autostart` | `zlm_server.py:1229` | `set_autostart(on) -> bool` |

---

## 7. 其它常用内部 API（签名速查）

来源池 `SourcePool`（`sources.py:69`，`srv.sources`）：

| 方法 | 位置 | 签名 / 返回 |
| --- | --- | --- |
| `add` | `sources.py:92` | `add(cfg) -> (id, err)`；id 为 `src_N` |
| `remove` | `sources.py:127` | `remove(id) -> bool` |
| `get` | `sources.py:148` | `get(id) -> dict|None`，返回含推导 `refs` 的副本 |
| `values` / `to_list` | `sources.py:153/156` | `-> list[dict]` |
| `update` | `sources.py:160` | `update(id, patch) -> dict|None`；网络源缺 URL 抛 `ValueError` |
| `probe` | `sources.py:246` | `probe(id) -> {id, health, error, last_probe}` |
| `probe_all` | `sources.py:272` | `probe_all() -> [{id, health}]`，并行探测 |

来源 dict 字段：`id, name, type, format, url, device, cfg, health, last_probe, last_error, enabled, tags, refs`。`health` ∈ `unknown|online|offline`（`sources.py:43`）。**新来源注册后 health 是 `unknown`，必须 `probe`/`probe_all` 才会变。**

转发矩阵 `RouteMatrix`（`route_matrix.py:22`，`srv.matrix`）：

| 方法 | 位置 | 签名 / 返回 |
| --- | --- | --- |
| `bind` | `route_matrix.py:73` | `bind(src, channel, role="primary") -> dict(edge)`；role 用 `"primary"/"backup"` |
| `unbind` | `route_matrix.py:104` | `unbind(src, channel) -> bool` |
| `set_active` | `route_matrix.py:121` | `set_active(channel, src) -> str(active_source)` |
| `failover` | `route_matrix.py:140` | `failover(channel) -> str|None` |
| `matrix` | `route_matrix.py:190` | `-> {sources, channels, edges, outputs}`，矩阵页数据源 |
| `topology` | `route_matrix.py:220` | `-> {nodes, links}`，拓扑页数据源 |

矩阵边 dict：`{src, channel, role, active}`（`route_matrix.py:18`）。

配置持久化 `ConfigStore`（`profiles.py:275`，`srv.store`）：`get(key, default=None)`（`:300`）、`set(key, value, autosave=True)`（`:303`）、`update(d, autosave=True)`（`:308`）、`flush() -> bool`（`:321`）、`load()`（`:284`）、`export(dst)` / `import_from(src)`（`:336/344`）。自动落盘防抖 1.2s（`schedule_save`）。

输出格式 `formats.py`：`INPUT_FORMATS`（`:25`，6 类输入规范）、`format_matrix()`（`:408` → `{"inputs","outputs","cells"}`，7×8=56 格，每格 `{in,out,support,note}`）、`OUTPUT_MATRIX_COLS`（`:324`，8 类输出及 note）、`describe_channel(cfg, ip, http_port)`（`:162`，该通道完整地址簿）。

---

## 8. 与 `V7_CONTRACT.md` 的不一致 / 实现坑（UI 工程师必读）

1. **`dashboard()` 的 `relay_chains` 走了回退分支**：源码 `zlm_server.py:2308` 调用 `self.get_relay_chains()`，但 `MediaServer` **没有**该方法（只有 `relay_chains()`，见 `:2068`），`hasattr` 为 False，于是永远走 `except` 里的 `sum(1 for ch ... if relay_from)`（`:2311`）。数值仍然对，但 UI 不要依赖 `get_relay_chains` 这个名字。契约 §3 列的是 REST `getRelayChains`（映射到 `zlm.relay_chains()`，`:1727`），Python 侧没有同名方法。

2. **`default_channel()` 默认 8 种输出全开**（`outputs=ALL_OUTPUTS`，`zlm_server.py:2115`），但 `scene="verify"` 的场景模板 patch 是 `outputs=["multicast","unicast","flv"]`（`profiles.py:28`）。契约 §2 只说"default_channel 仍需产出可直接启动的 cfg"，**没有**说默认只开组播+单播。UI 若照"7.0 默认组播+单播"假设会错——默认其实是全选。

3. **`add_channel` 返回二元组 `(bool, err)`**（`zlm_server.py:2150`），不是单个 bool；契约 §4 没写返回值。写成 `if srv.add_channel(cfg):` 永远为真。同理 `add_source -> (id, err)`、`del_source -> bool`、`del_channel -> bool`，四个方法返回类型不统一。

4. **网络来源强制 URL 校验（v7.7 新增）**：`SourcePool.add`（`sources.py:99`）对 `camera`/`url` 类型无 URL 时返回 `("", "网络摄像头/网络拉流必须填入地址...")`；`SourcePool.update`（`sources.py:181`）对同类缺 URL 直接 **抛 `ValueError`**。契约 §2/§4 未描述此校验。UI 保存来源时要分别处理"返回错误串"和"捕获 ValueError"两种情况（console_v7.py:903 有范例）。

5. **`SourcePool.update` 不能改 `last_probe`/`id`/`refs`**：`allowed` 元组（`sources.py:172`）只有 `name,type,format,url,device,cfg,health,last_error,enabled,tags`。契约 §4 写"update(id, patch) 任意字段"不准确。

6. **`format` 字段不参与输入构建**：真正决定 ffmpeg 输入的是 `type`（→ `cfg["source"]`，`zlm_server.py:818`）与 cfg 子字典；`format` 只是标签/显示。契约 §2 把 `format` 列为"输入格式标签"，与实现一致，但 UI 不应让改 format 看起来像切换协议。

7. **配置文件名仍是 v6**：`ConfigStore` 默认 `mediaserver_v6.json`、`ProfileLibrary` 默认 `protocol_profiles_v6.json`（`profiles.py:19-20`）。UI 若展示"配置文件路径"要显示实际值，不要自造 v7 文件名。

8. **`stats()` 与 `dashboard()` 无 `stats` key**：通道行内速率用 `ch.stats()` 或 `ch.control_info()["stats"]`；顶部卡片用 `dashboard()`。二者字段名不同（`mbps/mb/packets/bytes` vs `bytes_speed_mbps/history`）。

9. **`probe` 是异步封装、有 5 秒上限**：`sources.probe` 用后台线程 + `PROBE_JOIN_TIMEOUT=5`（`sources.py:42`），`probe_all` 并行（`sources.py:272`），单次最坏约 5s。UI 点击"探测"要给出加载态，别假设瞬时返回。

10. **`MediaServer.__init__` 不会自动 `start_http()`，也不会自动 `load_state()`**：最小片段里要给 UI 自己决定是否调用 `srv.load_state()`（恢复来源/矩阵/通道）与 `srv.start_http()`。若两者都要，建议顺序：`MediaServer()` → `load_state()` → `start_http()` → 按需 `start_all()`。
