# AI-VOX3 流媒体服务器

AI-VOX3 是一套运行在 Windows 上的多路采集 / 转发流媒体服务器。它将本机采集卡、屏幕、摄像头、NDI、网络拉流、级联流和声卡采集等来源转换为 H.264 + AAC 流，并按通道输出到组播、单播、HTTP-TS、HTTP-FLV、WebSocket-FLV、HLS、RTMP、SRT 等协议。

本仓库保存源码、WEB 管理页、文档与打包配置。当前源码版本为 **v10.3.0**。

## 主要功能

- 多来源：测试源、本地采集卡、屏幕抓取、网络摄像头、NDI、网络拉流、级联、声卡采集。
- 多通道：自由增删通道，独立配置输入 / 输出 / 编码，支持主备源与转发矩阵。
- 多协议输出：组播 UDP、单播 UDP、HTTP-TS、HTTP-FLV、WebSocket-FLV、HLS、RTMP 推送、SRT 推送、本地录制。
- 桌面控制台：`src/console_lite.py`，统计在上、功能在下，面向快速配置与监控。
- WEB 全功能配置台：内置 `web/web_dashboard.html`，服务启动后访问 `http://127.0.0.1:8090/`。
- 预览与工具：矩阵抓帧预览、拉流测试客户端、接收端、地址簿、日志与 API 调试页。
- 离线 WEB 依赖：`vendor/` 内包含 flv.js、hls.js、Chart.js，不依赖 CDN。

## 目录结构

```text
src/        Python 源码（服务端、桌面控制台、采集、编码、矩阵、工具）
web/        WEB 管理页 web_dashboard.html
vendor/     内联前端依赖（flv.js / hls.js / Chart.js）
spec/       PyInstaller 打包配置，包含历史版本
scripts/    启动脚本与 ffmpeg 安装脚本
docs/       使用说明、架构设计、API 指南、各版本交付概览
tests/      历史自测与集成验收脚本
assets/     图标资源
```

## 快速开始

### 源码运行

1. 使用 Windows + Python 3.13（需带 tkinter）。
2. 安装依赖：

   ```bat
   py -3.13 -m pip install -r requirements.txt
   ```

3. 准备 ffmpeg 工具：将 `ffmpeg.exe`、`ffplay.exe`、`ffprobe.exe` 放入 PATH，或放到程序同目录。
4. 启动桌面控制台：

   ```bat
   cd src
   py -3.13 console_lite.py
   ```

5. 浏览器打开 `http://127.0.0.1:8090/` 即可使用 WEB 配置台。

### 打包

`spec/` 中保留了从 v1 到 v10.3 的 PyInstaller 配置。当前主程序对应：

```text
spec/AI-VOX3流媒体服务器_v10.3.spec
spec/Setup_v10.3.spec
```

历史 spec 中的 `BASE` 路径是原开发机 / 共享盘路径，打包前请按本机实际位置修改；主程序入口为 `src/console_lite.py`，WEB 页面位于 `web/web_dashboard.html`。

## 文档

- `docs/使用说明_v10.3.txt`：面向使用者的完整说明。
- `docs/UI_API_GUIDE.md`：WEB 与 API 接口说明。
- `docs/架构设计与任务分工_v8.6.md`：架构设计资料。
- `docs/交付概览_v10.3.md`：v10.3 交付内容、验证记录与已知限制。
- `docs/overview.md`：v10.3 会话级变更摘要。

## 说明

- 本仓库不包含 exe、安装包、便携 zip 与 ffmpeg/ffplay 二进制文件；这些属于交付产物，不纳入源码仓库。
- `tests/` 中的脚本用于历史验收，部分脚本含原开发机路径，运行前可能需要按本机环境调整。
- 项目尚未声明开源许可证；如需公开授权，请另行补充 LICENSE。
