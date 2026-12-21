# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Live Audio Transcriber (onedir bundle).

Build:
    Windows:  powershell -ExecutionPolicy Bypass -File scripts\\build_windows.ps1
    Linux:    bash scripts/build_linux.sh

The ONNX models are NOT embedded in the bundle (they are ~490 MB and are
downloaded separately). The build scripts copy a local ``models/`` folder next
to the executable when it exists, otherwise the packaged app downloads the
models on first request:  LiveTranscriber --download-models
"""
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH)  # noqa: F821 - injected by PyInstaller
ICON_ICO = ROOT / "live_transcriber" / "assets" / "appicon.ico"

# The active app icon (window, tray, Alt+Tab) plus the PyInstaller exe resource.
datas = [
    (str(ROOT / "gnome-extension"), "gnome-extension"),
    (str(ROOT / "live_transcriber" / "assets"), "live_transcriber/assets"),
]
binaries = []
hiddenimports = ["PySide6.QtNetwork"]

# Native/binary-heavy packages need their package data, DLLs/.so files and
# submodules collected explicitly.
packages = ["sherpa_onnx", "onnxruntime", "soxr", "lingua", "sounddevice"]
if sys.platform == "win32":
    packages.append("pyaudiowpatch")
if sys.platform.startswith("linux"):
    packages.append("jeepney")

for pkg in packages:
    try:
        d, b, h = collect_all(pkg)
    except Exception as exc:  # package not installed on this platform
        print(f"[spec] collect_all({pkg}) skipped: {exc}")
        continue
    datas += d
    binaries += b
    hiddenimports += h

excludes = [
    "tkinter", "pytest", "unittest", "pydoc",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.Qt3DCore",
    "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "PySide6.QtCharts",
    "PySide6.QtDataVisualization", "PySide6.QtPdf", "PySide6.QtPdfWidgets",
    "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtDesigner", "PySide6.QtHelp",
    "PySide6.QtBluetooth", "PySide6.QtPositioning", "PySide6.QtSensors",
    "PySide6.QtSerialPort", "PySide6.QtSpatialAudio", "PySide6.QtTextToSpeech",
    "PySide6.QtWebChannel", "PySide6.QtWebSockets", "PySide6.QtStateMachine",
    "PySide6.QtRemoteObjects", "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets",
]

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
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
    name="LiveTranscriber",
    icon=str(ICON_ICO) if ICON_ICO.is_file() else None,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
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
    upx=False,
    upx_exclude=[],
    name="LiveTranscriber",
)
