# 本次会话概览 — AI-VOX3 流媒体服务器 v10.3.0

## 完成了什么

承接用户截图反馈「操作失败：未找到 ffplay / VLC」与诉求「将 ffmpeg 等插件打包到安装包，一并安装，避免运行出错」，把 ffplay 与全套插件真正打进安装包，并顺带修掉一个会吃掉用户安装包的卸载 Bug。

- **ffplay 内嵌**：`ffplay.exe`（220.3 MB，与 ffmpeg 同一 build）进入 `assets_v102`、Setup `datas`、安装器 `PAYLOAD`；安装 / 校验 / 卸载三处由同一份清单驱动。
- **探测顺序修正**：`av_server.find_ffplay()` 改为「安装目录 / exe 同目录 → ffmpeg 所在目录 → PATH」，与 `find_ffmpeg()` 对齐；`zlm_server` 转出 `find_ffplay` / `app_dirs`；`console_lite._find_ffplay()` 统一走同一入口。
- **自检覆盖 ffplay**：抽出 `_probe_bin()`，ffmpeg 与 ffplay 各跑 `-version`，两者都通过才算安装成功，结果写入 `安装日志.txt`。
- **安装体验**：安装界面显示实时写入进度；主程序缺 ffplay 时只记日志不弹框；播放失败提示改为三条可操作方案。
- **卸载 Bug 修复**：原 `do_uninstall()` 无条件 `os.replace(sys.executable, ...)`，用户双击下载的安装包再点卸载会把安装包搬进安装目录并删除（本次实测连构建产物都被吃掉）。现按「运行中的 exe 是否在安装目录内」分流处理。
- **版本升 10.3.0**：后端 `VERSION`、桌面标题、WEB 标题/徽章、spec 名、`DisplayVersion`、使用说明全部同步；拉流测试客户端本版未改动，保持 v10.2.0。

## 关键决策

| 决策 | 理由 | 代价 |
|---|---|---|
| 内嵌 ffplay 而非写内置播放器 | 用户要的是「不报错」，ffplay 是零风险现成方案 | 安装包 137 MB → 217 MB |
| 主程序 exe 仍不内嵌 ffmpeg/ffplay | 保持主程序 12 MB 轻量，插件由安装包释放到同目录 | 主程序需与插件同目录（探测已覆盖） |
| 版本升 10.3.0 而非 10.2.1 | 交付物内容（含安装包体积）明显变化，同名会与 v10.2 混淆 | 新增 spec / 交付目录各一套 |
| 本地 `C:/temp/wm103` 构建后回拷 | UNC 路径下 PyInstaller 并行易卡死 | 需多一步回拷 |

## 验证结论

| 项目 | 结果 |
|---|---|
| 播放器探测（真实文件系统 + 真实导入） | **7/7 PASS** |
| 安装包端到端实测（安装→启动→卸载→再装→自删） | **18/18 PASS** |
| 交付目录成品复验（同一脚本跑交付件） | **18/18 PASS** |
| 稳定性回归 `_tmp_v12_stability_verify.py` | 23/23 |
| 多流回归 `_tmp_v12_multistream_verify.py` | 19/19 |
| 进程治理 `_tmp_v102_proc_verify.py` | 9/9（首轮 1 项失败为端口未释放的环境干扰，复跑全绿） |
| 退出 `_tmp_v102_exit_verify.py` | 9/9 |

关键实测数据：安装目录 ffmpeg 218.9 MB / ffplay 220.3 MB，两者 `-version` 均为 `2026-11-09-git-16a345b022-full_build`；主程序真实启动后窗口标题 `AI-VOX3 流媒体服务器 v10.3`、`/index/api/version` 返回 `10.3.0`；`/U` 卸载后 ffmpeg/ffplay 清除干净且**外部安装包本体保持 217.3 MB 未被删**。

## 交付位置

`Y:\deepseek\组播\AI-VOX3流媒体服务器_v10_3_交付\`（合计 898.9 MB，含 Setup 217.3 MB 与便携 zip 207.2 MB）

## 已知限制

1. 安装包 217.3 MB（ffplay full build 不可再压）。
2. Setup 为 onefile，双击后需先解压约 460 MB，首次出现窗口需 10~25 秒。
3. 未内嵌 ffprobe（音频探测已改用 ffmpeg 完成）。
4. 未做代码签名，SmartScreen 可能提示。
5. 从 v10.2 覆盖安装时，旧 `v10.2.0` exe 不会被自动清理（卸载清单按文件名匹配）。

## 后续

未做 Authenticode 签名；auto 模式只在启动瞬间探测源音轨；独立声卡源画面为黑场；本机无浏览器，WEB 页未做真实渲染截图（桌面端已真实截图验收）；建议目标机器实装一次并做 24h 连续出流压测。详见交付概览「已知限制」与「下一步建议」。
