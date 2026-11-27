# v7 共享接口契约（所有组员必读，禁止越界改文件）

定位：**多通道 · 多来源 · 多格式 · 转发服务器**（AI-VOX3 MediaServer v7）
基线：v6（`zlm_server.py` 1957 行 / `console_v6.py` 1105 行 / `web_dashboard.html` 444 行 / `formats.py` / `profiles.py`）
Python：`D:/Users/Administrator/AppData/Local/Programs/Python/Python313/python.exe`（带 tkinter）
工作目录：`C:/Users/Administrator/WorkBuddy/2026-11-16-21-04-11/win_mcast_tx`

## 0. 本次要解决的核心缺口（真实问题，不是包装）
v6 里 `MediaChannel` = 硬绑定 1 个 `source` 字符串 + 1 次编码 + N 个输出。
"多来源"没有成为一等实体：来源不可复用、不可独立探测健康、不可主备切换、不可一路来源扇出到多个通道、不可级联中继。
v7 必须把 **来源(Source)** 独立成可注册/可探测/可复用的实体，并用 **转发矩阵(Route Matrix)** 描述「来源 → 通道 → 输出」的多对多路由。

## 1. 文件所有权（严格遵守，绝不交叉写）
| 成员 | 独占可写文件 | 禁止写 |
| --- | --- | --- |
| core-engine | `zlm_server.py`、新建 `sources.py`、新建 `route_matrix.py` | 其它所有 |
| formats-docs | `formats.py`、`profiles.py`、新建 `使用说明_v7.txt` | 其它所有 |
| desktop-ui | 新建 `console_v7.py`、新建 `matrix_view.py` | 其它所有 |
| web-ui | `web_dashboard.html` | 其它所有 |
| team-lead | `V7_CONTRACT.md`、`spec/*`、`setup_installer_v7.py`、交付目录 | 上面 4 组的文件 |

一律**只读**其它组文件来获取信息；需要对方改动时用 SendMessage 协调，不要自己动手。

## 2. 数据模型（契约，必须逐字段一致）

### Source（来源，一等实体，dict）
```
id        : "src_1"                     唯一，自动分配
name      : "海康大门主码流"            显示名
type      : test|capture|screen|camera|ndi|url|relay
format    : lavfi|dshow|gdigrab|rtsp|rtmp|hls|http-flv|udp|srt|ndi   （输入格式标签）
url       : ""                         url/relay 类型的完整地址
device    : ""                         capture/ndi 的设备名
cfg       : {...}                      该来源转成 ffmpeg 输入参数所需的完整配置片段
                                      （复用 v6 通道 cfg 的字段：brand/ip/user/pwd/rtsp_port/
                                        channel/stream_type/use_ipc/camera_url/vdevice/mic/
                                        screen_mode/window_title/screen_region/screen_audio/
                                        ndi_device/ndi_audio/url/width/height/fps）
health    : unknown|online|offline      健康状态
last_probe: 0.0                        上次探测时间戳
last_error: ""
enabled   : true
tags      : []                         分类标签，如 ["安防","主码流"]
refs      : []                         引用本来源的通道 key（由矩阵推导，不持久化）
```

### Channel cfg 新增字段（向后兼容，旧配置必须能跑）
```
sources       : ["src_1","src_2"]      有序：主源、备源...（可空）
active_source : "src_1"                当前实际使用的来源
failover      : true                   主源失败自动切下一个备源
relay_from    : ""                     可选，级联上游通道 key 或 URL
```
**兼容规则**：若 `sources` 为空，则回退用原有 `source`/`url`/`camera_url` 等字段构建临时来源，行为与 v6 完全一致。`default_channel()` 仍需产出可直接启动的 cfg。

### Route（转发边）
```
{ "src": "src_1", "channel": "live/ch1", "role": "primary", "active": true }
```
矩阵 = 来源×通道 的绑定边集合；输出侧沿用通道 `cfg["outputs"]`。
拓扑 = `来源节点 → 通道节点 → 输出节点` 三段图，供 UI 画线。

## 3. REST API 新增（`/index/api/<name>`，统一返回 `{"code":0,"data":...}`）
| name | 关键参数 | data |
| --- | --- | --- |
| getSourceList | — | list[Source] |
| getSourceInfo | id | Source |
| addSource | name,type,format,url,device,cfg(JSON串) | {"id":...} |
| delSource | id | {"ok":true} |
| updateSource | id + 任意字段 | Source |
| probeSource | id | {"health":...,"error":...} |
| probeAllSources | — | list[{id,health}] |
| getRouteMatrix | — | {"sources":[...],"channels":[...],"edges":[...],"outputs":[{channel,outputs}]} |
| bindSource | src,channel,role=primary|backup | edge |
| unbindSource | src,channel | {"ok":true} |
| setActiveSource | channel,src | {"active_source":...} |
| getTopology | — | {"nodes":[...],"links":[...]} |
| getFormatMatrix | — | {"inputs":[...],"outputs":[...],"cells":[{in,out,support,note}]} |
| getRelayChains | — | list[链] |
| failoverChannel | channel | {"active_source":...} |

`getApiList` 必须包含以上全部。`VERSION = "7.0.0"`。

## 4. Python 内部 API（core-engine 提供，desktop-ui 直接 import 调用）
```
from zlm_server import MediaServer, MediaChannel
srv.sources                      -> SourcePool
   .add(cfg)->(id,err)  .remove(id)->bool  .get(id)->Source|None
   .values()->list  .update(id,patch)  .probe(id)->dict  .probe_all()->list
   .to_list()->list[dict]
srv.matrix                       -> RouteMatrix
   .bind(src_id, channel_key, role)  .unbind(src_id, channel_key)
   .set_active(channel_key, src_id)  .failover(channel_key)
   .matrix()->dict  .topology()->dict
srv.add_source(cfg) / srv.del_source(id)      # 走 hook + 自动保存
ch.set_active_source(id) / ch.failover()       # MediaChannel
```
来源探测要求真实：`url/rtsp` 用 ffprobe 或 ffmpeg 短连（超时 3~5s，不阻塞 UI）；`device/dshow` 用已探测设备名比对；`test` 恒 online；`relay` 探测本机 HTTP 端口。禁止写死"全部 online"。

## 5. 转发矩阵 / 多格式（formats-docs）
`formats.py` 新增 `format_matrix()`：输入 6 类 × 输出 8 类的支持矩阵，每格给 `support`（native|transcode|unsupported）与 `note`（为什么、需要什么编码参数）。`api_format_matrix()` 返回 JSON 结构。保留 v6 全部既有函数与 `reference_text()`。
`profiles.py` 新增 3 个 v7 场景：多来源主备、一路来源扇出多路通道、级联中继；`ConfigStore` 需能持久化 `sources`/`matrix` 字段（新增可选键，不破坏旧配置）。

## 6. UI 规范（design-ui，desktop-ui / web-ui 共同遵守）
沿用 `ui_theme.py` 深色科技蓝（BG_CARD/BG_ELEV/CYAN/GREEN/FG/FG_MUTED/UI_FONT/MONO），不另起配色。
桌面端 `console_v7.py` 左侧分类导航在 v6 十分区基础上**新增**：`来源中心`、`转发矩阵`、`级联拓扑`；三页是本次重点，必须能真实操作（新增/编辑/删除/探测来源、连线绑定、主备切换、矩阵单元格点选）。
矩阵可视化 `matrix_view.py`：tkinter Canvas 画 N×M 网格，单元格显示 ●(已绑定/主源) ◐(备源) ○(未绑定)，点击切换，带图例、行列标题、空态提示、hover 提示；数据来自 `srv.matrix.matrix()`。
状态覆盖：默认 / 加载中 / 空 / 错误 / 成功 / 禁用 / 运行中。中文标签、等宽数字、控件尺寸统一、无遮挡。
WEB 端 `web_dashboard.html` 增加同名三页，调用第 3 节 REST API，与软件端**同权限同数据源**；保留 v6 已有 7 页不删。

### 6.1 功能菜单样式（用户截图明确指定，最高优先级，desktop-ui / web-ui 必须落实）
用户给了一张截图并说"ui 功能菜单用这个样式就很好"。截图是浅色，但按 design-ui 决策优先级，保留项目既有**深色科技蓝基线不变**，只采用其**布局语言**：分组卡片 + 胶囊按钮网格。

一张分组卡片的构成：
1. 容器：圆角矩形 rx≈12，0.5~1px 主题色描边，内边距 14~16px，底色略浅于页面底；卡片之间纵向 gap≈12px；整体扁平，禁止渐变/阴影/发光。
2. 卡片头（横向一行）：左侧 20px 编号圆圈「① ② ③」（主题色底/字）+ 主标题「中文 · English」14px/500 + 括号副标题 12px 次级色（如「可注册 / 可复用 / 可探测」）；**右上角**分类计数标签 11px 主题色（如「7 类来源」）。
3. 卡片体：等宽胶囊按钮网格，每行 4 个、自动换行，gap≈10px；按钮 rx≈8、padding 8px、文字居中 12px、主题色浅填充 + 细描边。
4. 状态必须可区分：默认（浅填充+细描边）/ hover（提亮）/ 选中（2px 主题色描边 + 字重 500）/ 禁用（中性底 + 弱字）/ 加载中 / 空态。

分组建议（每组的胶囊必须真实切到对应功能页，不得丢功能）：
- ① 来源与采集 · Source Pool（可注册/可复用/可探测）→ 来源中心 / 输入采集 / 自动探测 / 场景向导，右上角「7 类来源」
- ② 转发与路由 · Route Matrix（多对多/主备/级联）→ 转发矩阵 / 级联拓扑 / 通道控制 / 输出分发，右上角「4 项能力」
- ③ 分发与格式 · Outputs（一次编码/多协议扇出）→ 地址与格式 / 编码画质 / 系统设置 / 日志事件，右上角「8 种格式」
- ④ 总览大屏可独立置顶或并入第①组，但必须保留入口

深色落地映射（ui_theme）：卡片底 `BG_CARD`、描边 `CYAN`（低不透明度）、胶囊底 `BG_ELEV`、胶囊字 `CYAN`/`FG`、选中态 `CYAN` 加粗描边、禁用 `FG_MUTED`、标题 `FG`、副标题 `FG_MUTED`。
WEB 端用等价 CSS 变量实现同样的分组卡片 + 胶囊网格，替换原有竖排页签导航（或在其上方作为功能入口区），深色主题不变。

## 7. 验收（每人自查，team-lead 终验）
1. `python -c "import py_compile; py_compile.compile('<你的文件>', doraise=True)"` 全通过
2. core-engine：旧配置（无 sources）能启动发流；新增 2 来源 → 绑定同一通道 → 主备切换 → 矩阵/拓扑 API 返回正确；`getApiList` 含全部新 API
3. formats-docs：`format_matrix()` 覆盖 6×8 且每格有 note；旧 `reference_text()` 不回退
4. desktop-ui：GUI 能构建、逐页切换无异常、矩阵页可点选
5. web-ui：HTML 含全部新页与 API 调用，HTTP 拉流地址仍有效
6. 交叉：真实启动服务器 → 2 通道并发发流 → 组播收 1316B TS(0x47) + HTTP-FLV 拉流成功
7. 交付：Setup exe + 便携 zip + SHA-256（含签名状态），桌面交付目录

## 8. 协作纪律
- 完成后用 `SendMessage` 给 `team-lead` 汇报：改了哪些文件、新增 API/类、自查结果、遗留问题。
- 发现需要别人改文件 → `SendMessage` 给对方并抄送 team-lead，不要越界。
- 不要运行会覆盖别人产物的打包命令；打包只由 team-lead 做。
