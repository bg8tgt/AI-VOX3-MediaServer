# -*- mode: python ; coding: utf-8 -*-
# AI-VOX3 流转发服务器 · 精简版 v8 —— 统计在上 / 功能在下
# 主程序 console_lite.py；后端引擎 zlm_server.py 及间接依赖全部列入 hiddenimports
BASE = 'Y:/deepseek/组播/win_mcast_tx'

a = Analysis(
    ['../console_lite.py'],
    pathex=[BASE],
    binaries=[],
    datas=[(BASE + '/app.ico', '.'), (BASE + '/web_dashboard.html', '.')],
    hiddenimports=[
        'ui_theme', 'zlm_server', 'av_server', 'camera_presets', 'formats',
        'sources', 'route_matrix', 'lan_discovery', 'profiles',
        'autodetect', 'audio_devices', 'dashboard_view', 'matrix_view',
        'screen_capture',   # v8.8：多屏/窗口枚举（屏幕抓取来源依赖）
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['console_v7', 'console_v6', 'av_client', 'av_gateway', 'ndi_bridge', 'flv_relay'],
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
    name='AI-VOX3流媒体服务器_精简版',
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
