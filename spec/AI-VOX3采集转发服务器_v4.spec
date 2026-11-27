# -*- mode: python ; coding: utf-8 -*-
BASE = 'C:/Users/Administrator/WorkBuddy/2026-11-16-21-04-11/win_mcast_tx'

a = Analysis(
    ['../av_gateway_multi.py'],
    pathex=[BASE],
    binaries=[],
    datas=[(BASE + '/app.ico', '.')],
    hiddenimports=['camera_presets', 'ndi_bridge', 'flv_relay', 'channel_manager',
                   'av_gateway', 'av_server', 'ui_theme', 'audio_devices'],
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
    name='AI-VOX3采集转发服务器_v4',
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
