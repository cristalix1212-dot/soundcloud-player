"""Build SoundCloudPlayer.exe (one-folder bundle).

Usage:  python build_exe.py [--console]
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
BUILD = ROOT / "build"


def main() -> int:
    ap = argparse.ArgumentParser(description="Build SoundCloudPlayer.exe")
    ap.add_argument("--console", action="store_true", help="console build (debugging)")
    opts = ap.parse_args()

    sep = ";" if os.name == "nt" else ":"
    name = "SoundCloudPlayer" + ("-console" if opts.console else "")

    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--name", name,
        "--distpath", str(DIST),
        "--workpath", str(BUILD / "work"),
        "--specpath", str(BUILD),
        # one-folder: the one-file bootloader fails on non-ASCII install paths
        "--console" if opts.console else "--windowed",
        "--icon", str(ROOT / "assets" / "icon.ico"),
        "--add-data", f"{ROOT / 'web' / 'templates'}{sep}web/templates",
        "--add-data", f"{ROOT / 'web' / 'static'}{sep}web/static",
        "--add-data", f"{ROOT / 'assets' / 'icon.ico'}{sep}assets",
        "--additional-hooks-dir",
        str(Path(__import__("webview").__file__).parent / "__pyinstaller"),
        "--additional-hooks-dir",
        str(Path(__import__("pythonnet").__file__).parent / "_pyinstaller"),
        "--collect-all", "flask",
        "--collect-all", "jinja2",
        "--collect-all", "webview",
        "--hidden-import", "webview.platforms.winforms",
        "--hidden-import", "webview.platforms.edgechromium",
        "--hidden-import", "clr",
        "--exclude-module", "tkinter",
        "--exclude-module", "numpy",
        "--exclude-module", "yt_dlp",
        "--exclude-module", "imageio_ffmpeg",
        str(ROOT / "app.py"),
    ]

    print("Running PyInstaller…")
    rc = subprocess.call(args)
    if rc != 0:
        return rc

    exe = DIST / name / f"{name}.exe"
    if not exe.exists():
        raise SystemExit("build finished but the exe is missing")
    total = sum(f.stat().st_size for f in (DIST / name).rglob("*") if f.is_file())
    print(f"\nBuilt: {exe}\nFolder size: {total / 1e6:.0f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
