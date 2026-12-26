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

BDA_EXE = os.path.join(ROOT, "src", "skytv", "bin", "skytv_bda.exe")


def vc_runtime_for_daemon():
    """Visual C++ runtime DLLs to place next to skytv_bda.exe.

    The daemon is built with /MD. PyInstaller keeps PySide6's copy of MSVCP140.dll inside
    _internal\\PySide6, where the daemon does not look, so on a PC without the Visual C++
    redistributable it could not start. Windows searches the folder of an exe first, so copies
    next to it always work. They must not be older than the toolset that built the daemon.
    """
    import sys

    if sys.platform != "win32":
        return []
    import pefile
    import PySide6

    daemon = pefile.PE(BDA_EXE, fast_load=True)
    need = (daemon.OPTIONAL_HEADER.MajorLinkerVersion, daemon.OPTIONAL_HEADER.MinorLinkerVersion)
    src_dir = os.path.dirname(PySide6.__file__)
    found = []
    for name in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        path = os.path.join(src_dir, name)
        if not os.path.isfile(path):
            raise SystemExit(f"VC++ runtime {name} not found in {src_dir}")
        pe = pefile.PE(path, fast_load=True)
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        info = pe.VS_FIXEDFILEINFO[0]
        have = (info.FileVersionMS >> 16, info.FileVersionMS & 0xFFFF)
        if have < need:
            raise SystemExit(f"{path} is version {have}, older than the daemon's toolset {need}")
        print(f"VC++ runtime for skytv_bda.exe: {path} {have[0]}.{have[1]} (daemon toolset {need[0]}.{need[1]})")
        found.append((path, os.path.join("skytv", "bin")))
    return found


binaries = [
    (BDA_EXE, os.path.join("skytv", "bin")),
    (os.path.join(ROOT, "vendor", "mpv", "libmpv-2.dll"), "."),
] + vc_runtime_for_daemon()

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
