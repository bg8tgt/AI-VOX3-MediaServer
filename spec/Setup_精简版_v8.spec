# -*- mode: python ; coding: utf-8 -*-
# 精简版 v8 安装器：内嵌 主程序exe / 接收端exe / web面板 / 说明 / bat
BASE = 'Y:/deepseek/组播/win_mcast_tx'
A = BASE + '/assets_lite/'

datas = [
    (A + 'AI-VOX3流媒体服务器_精简版.exe', 'assets'),
    (A + 'AI-VOX3音视频接收端_v3.exe', 'assets'),
    (A + '使用说明.txt', 'assets'),
    (A + '安装ffmpeg到本目录.bat', 'assets'),
    (A + 'web_dashboard.html', 'assets'),
    (A + '启动流媒体服务器.bat', 'assets'),
    (A + '启动接收端.bat', 'assets'),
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
    name='Setup_AI-VOX3流媒体服务器_精简版',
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
