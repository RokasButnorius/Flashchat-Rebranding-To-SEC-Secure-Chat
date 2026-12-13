# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

# Optional HEIC support (pillow-heif). Empty if it isn't installed.
heif_hidden = []
heif_binaries = []
try:
    heif_hidden = collect_submodules('pillow_heif')
    heif_binaries = collect_dynamic_libs('pillow_heif')
except Exception:
    pass

# Optional calling extras -- screen capture (mss) and WASAPI loopback
# (soundcard). Collecting them explicitly avoids "module not found" at
# runtime in the frozen build.
call_hidden = []
call_binaries = []
for _mod in ('mss', 'soundcard'):
    try:
        call_hidden += collect_submodules(_mod)
        call_binaries += collect_dynamic_libs(_mod)
    except Exception:
        pass


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=heif_binaries + call_binaries,
    datas=[('logo.ico', '.'), ('source', 'source'), ('crypto', 'crypto'), ('network', 'network')],
    hiddenimports=['pillow_heif', 'PySide6.QtMultimedia'] + heif_hidden + call_hidden,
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
    name='Sec',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['logo.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Sec',
)
