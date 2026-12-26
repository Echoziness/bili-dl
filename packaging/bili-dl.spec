# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir spec for the single-entrypoint Windows portable bili-dl.exe."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
CACHE_DIR = ROOT / "tmp" / "packaging-cache"
ICON_PATH = ROOT / "packaging" / "assets" / "bili-dl.ico"

pn_datas, pn_binaries, pn_hiddenimports = collect_all("pythonnet")
clr_datas, clr_binaries, clr_hiddenimports = collect_all("clr_loader")
wv_datas, wv_binaries, wv_hiddenimports = collect_all("webview")

uvicorn_hidden = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
]

datas = [
    (str(ROOT / "src" / "bili_dl" / "web" / "static"), "bili_dl/web/static"),
    (str(CACHE_DIR / "THIRD-PARTY-LICENSES"), "THIRD-PARTY-LICENSES"),
    *pn_datas,
    *clr_datas,
    *wv_datas,
]

ffmpeg_bin = CACHE_DIR / "ffmpeg" / "bin" / "ffmpeg.exe"
binaries = [
    (str(ffmpeg_bin), "bin"),
    *pn_binaries,
    *clr_binaries,
    *wv_binaries,
]

hiddenimports = [
    "webview.platforms.edgechromium",
    "webview.platforms.winforms",
    "clr",
    "bili_dl.web.desktop",
    *collect_submodules("bili_dl.web"),
    *uvicorn_hidden,
    *pn_hiddenimports,
    *clr_hiddenimports,
    *wv_hiddenimports,
]

a = Analysis(
    [str(ROOT / "packaging" / "gui_entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "imageio_ffmpeg",
        "tkinter",
        "unittest",
        "pytest",
        "textual",
        "rich",
        "IPython",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="bili-dl",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ICON_PATH) if ICON_PATH.is_file() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="bili-dl",
)
