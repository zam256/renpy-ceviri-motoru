# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: Ren'Py TR Studio (Windows / macOS / Linux)."""

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).resolve().parent

datas = [(str(ROOT / "web"), "web")]
binaries = []
hiddenimports = []

for pkg in ("ctranslate2", "sentencepiece"):
    try:
        pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg)
        datas += pkg_datas
        binaries += pkg_bins
        hiddenimports += pkg_hidden
    except Exception:
        pass

for pkg in (
    "uvicorn",
    "fastapi",
    "pydantic",
    "httpx",
    "huggingface_hub",
    "anyio",
    "starlette",
    "renpy_tr",
):
    try:
        hiddenimports += collect_submodules(pkg)
    except Exception:
        pass

# Tekrarları temizle
hiddenimports = sorted(set(hiddenimports))

block_cipher = None

a = Analysis(
    [str(ROOT / "packaging" / "entrypoint.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "IPython", "matplotlib", "pandas", "scipy", "notebook"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

if sys.platform == "win32":
    exe_gui = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="RenPy-TR-Studio",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
    )
    exe_cli = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="renpy-ceviri",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=True,
    )
    coll = COLLECT(
        exe_gui,
        exe_cli,
        a.binaries,
        a.zipfiles,
        a.datas,
        strip=False,
        upx=False,
        name="RenPy-TR-Studio",
    )
elif sys.platform == "darwin":
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="RenPy-TR-Studio",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.zipfiles,
        a.datas,
        strip=False,
        upx=False,
        name="RenPy-TR-Studio",
    )
    app = BUNDLE(
        coll,
        name="RenPy-TR-Studio.app",
        bundle_identifier="io.github.zam256.renpy-tr-studio",
        info_plist={
            "CFBundleDisplayName": "Ren'Py TR Studio",
            "CFBundleShortVersionString": "0.1.0",
            "CFBundleVersion": "0.1.0",
            "NSHighResolutionCapable": True,
        },
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="RenPy-TR-Studio",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=True,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.zipfiles,
        a.datas,
        strip=False,
        upx=False,
        name="RenPy-TR-Studio",
    )
