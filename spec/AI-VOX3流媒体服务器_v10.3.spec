# -*- mode: python ; coding: utf-8 -*-
# AI-VOX3 流媒体服务器 v10.3 —— 全插件内嵌（ffmpeg + ffplay）/ 本地预览不再报缺失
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
        'screen_capture',   # 多屏/窗口枚举（屏幕抓取来源依赖）
        'cache_manager',    # v11：缓存扫描与定时/容量双触发清理
        'ndi_bridge',       # v10.2：NDI 推流（缺 Runtime 时自动跳过）
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['console_v7', 'console_v6', 'av_client', 'av_gateway', 'flv_relay'],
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
    name='AI-VOX3流媒体服务器_v10.3.0',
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
