# -*- mode: python ; coding: utf-8 -*-
# AI-VOX3 拉流测试客户端 v10.2 —— 独立 EXE，全协议拉流测试（稳定播放/低延迟双模式）
BASE = 'Y:/deepseek/组播/win_mcast_tx'

a = Analysis(
    ['../stream_tester.py'],
    pathex=[BASE],
    binaries=[],
    datas=[(BASE + '/app.ico', '.')],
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
    name='AI-VOX3拉流测试客户端_v10.2.0',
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
