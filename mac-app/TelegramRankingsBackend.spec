# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
APP_SRC = ROOT / 'tgreactsort'

a = Analysis(
    [str(APP_SRC / 'monthly_server.py')],
    pathex=[],
    binaries=[],
    datas=[
        (str(APP_SRC / 'web' / 'monthly.html'), 'web'),
        (str(APP_SRC / 'web' / 'monthly.css'), 'web'),
        (str(APP_SRC / 'web' / 'monthly.js'), 'web'),
    ],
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
    [],
    exclude_binaries=True,
    name='TelegramRankingsBackend',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='TelegramRankingsBackend',
)
