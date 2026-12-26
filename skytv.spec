# -*- mode: python ; coding: utf-8 -*-
import os

ROOT = os.path.abspath(SPECPATH)

datas = [
    (os.path.join(ROOT, "assets", "app.ico"), "assets"),
    (os.path.join(ROOT, "assets", "app.png"), "assets"),
    (os.path.join(ROOT, "driver", "Install-SkyTvDriver.ps1"), "driver"),
    (os.path.join(ROOT, "driver", "Install-SkyTvDriver.cmd"), "driver"),
    (os.path.join(ROOT, "driver", "win11_x64", "skyhdred.inf"), os.path.join("driver", "win11_x64")),
    (os.path.join(ROOT, "driver", "win11_x64", "amd64", "skytvhdred.cat"), os.path.join("driver", "win11_x64", "amd64")),
    (os.path.join(ROOT, "driver", "win11_x64", "amd64", "skytvhdred.rom"), os.path.join("driver", "win11_x64", "amd64")),
    (os.path.join(ROOT, "driver", "win11_x64", "amd64", "skytvhdred.sys"), os.path.join("driver", "win11_x64", "amd64")),
]

binaries = [
    (os.path.join(ROOT, "src", "skytv", "bin", "skytv_bda.exe"), os.path.join("skytv", "bin")),
    (os.path.join(ROOT, "vendor", "mpv", "libmpv-2.dll"), "."),
]

excludes = [
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtDesigner",
    "PySide6.QtTest",
    "tkinter",
]

a = Analysis(
    [os.path.join(ROOT, "run_skytv.py")],
    pathex=[os.path.join(ROOT, "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=["mpv"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SkyTvHdRedStudio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch="x86_64",
    icon=os.path.join(ROOT, "assets", "app.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="SkyTvHdRedStudio",
)
