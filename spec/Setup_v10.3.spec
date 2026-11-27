# -*- mode: python ; coding: utf-8 -*-
# AI-VOX3 流媒体服务器 v10.3 安装器
# 内嵌：主程序exe / 接收端exe / 拉流测试客户端exe / ffmpeg.exe / ffplay.exe / web面板 / 说明 / bat
# ffplay.exe 为 v10.3 新增：本地「▶ 用 ffplay / VLC 播放」不再依赖目标机预装播放器。
BASE = 'Y:/deepseek/组播/win_mcast_tx'
A = BASE + '/assets_v102/'

datas = [
    (A + 'AI-VOX3流媒体服务器_v10.3.0.exe', 'assets'),
    (A + 'AI-VOX3音视频接收端_v3.exe', 'assets'),
    (A + 'AI-VOX3拉流测试客户端_v10.2.0.exe', 'assets'),
    (A + '使用说明.txt', 'assets'),
    (A + '安装ffmpeg到本目录.bat', 'assets'),
    (A + 'ffmpeg.exe', 'assets'),
    (A + 'ffplay.exe', 'assets'),
    (A + 'web_dashboard.html', 'assets'),
    (A + '启动流媒体服务器.bat', 'assets'),
    (A + '启动接收端.bat', 'assets'),
    (A + '启动拉流测试客户端.bat', 'assets'),
]

a = Analysis(
    ['../setup_installer_lite_v8.py'],
    pathex=[BASE],
    binaries=[],
    datas=datas,
    hiddenimports=['ui_theme'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='Setup_AI-VOX3流媒体服务器_v10.3.0',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[BASE + '/app.ico'],
)
