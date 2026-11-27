# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['../setup_installer.py'],
    pathex=[],
    binaries=[],
    datas=[('C:/Users/Administrator/WorkBuddy/2026-11-16-21-04-11/win_mcast_tx/assets/AI-VOX3组播发送端_v2.exe', 'assets'), ('C:/Users/Administrator/WorkBuddy/2026-11-16-21-04-11/win_mcast_tx/assets/AI-VOX3接收端_v2.exe', 'assets'), ('C:/Users/Administrator/WorkBuddy/2026-11-16-21-04-11/win_mcast_tx/assets/使用说明.txt', 'assets'), ('C:/Users/Administrator/WorkBuddy/2026-11-16-21-04-11/win_mcast_tx/assets/启动发送端.bat', 'assets'), ('C:/Users/Administrator/WorkBuddy/2026-11-16-21-04-11/win_mcast_tx/assets/启动接收端.bat', 'assets')],
    hiddenimports=[],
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
    name='Setup_AI-VOX3音频工具_v2',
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
    icon=['C:/Users/Administrator/WorkBuddy/2026-11-16-21-04-11/win_mcast_tx/app.ico'],
)
