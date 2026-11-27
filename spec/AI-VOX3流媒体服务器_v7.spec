# -*- mode: python ; coding: utf-8 -*-
BASE = 'C:/Users/Administrator/WorkBuddy/2026-11-16-21-04-11/win_mcast_tx'

a = Analysis(
    ['../console_v7.py'],
    pathex=[BASE],
    binaries=[],
    datas=[(BASE + '/app.ico', '.'), (BASE + '/web_dashboard.html', '.')],
    hiddenimports=['zlm_server', 'sources', 'route_matrix', 'matrix_view',
                   'camera_presets', 'ndi_bridge', 'flv_relay',
                   'av_server', 'ui_theme', 'audio_devices', 'dashboard_view',
                   'autodetect', 'formats', 'profiles', 'av_client', 'av_gateway',
                   'console_v6', 'lan_discovery'],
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
    name='AI-VOX3流媒体服务器_v7',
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
