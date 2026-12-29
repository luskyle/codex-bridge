#!/usr/bin/env python3
"""Create a clickable macOS .app launcher for the Qt control panel."""

from __future__ import annotations

import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
APP_NAME = "Codex Bridge.app"
APP_ICON = PROJECT_DIR / "assets" / "codex-bridge.svg"
ICON_FILENAME = "AppIcon.icns"
ICONSET_SIZES = {
    "icon_16x16.png": 16,
    "icon_16x16@2x.png": 32,
    "icon_32x32.png": 32,
    "icon_32x32@2x.png": 64,
    "icon_128x128.png": 128,
    "icon_128x128@2x.png": 256,
    "icon_256x256.png": 256,
    "icon_256x256@2x.png": 512,
    "icon_512x512.png": 512,
    "icon_512x512@2x.png": 1024,
}


def build_icns(source: Path, destination: Path) -> None:
    """Render the SVG logo into a multi-resolution macOS .icns file."""
    if not source.exists():
        raise FileNotFoundError(f"App icon source not found: {source}")
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    renderer = QSvgRenderer(str(source))
    if not renderer.isValid():
        raise RuntimeError(f"Unable to render app icon: {source}")
    iconutil = shutil.which("iconutil") or "/usr/bin/iconutil"
    with tempfile.TemporaryDirectory(prefix="codex-bridge-icon-") as directory:
        iconset = Path(directory) / "AppIcon.iconset"
        iconset.mkdir()
        for filename, size in ICONSET_SIZES.items():
            image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            renderer.render(painter)
            painter.end()
            if not image.save(str(iconset / filename), "PNG"):
                raise RuntimeError(f"Unable to write app icon bitmap: {filename}")
        result = subprocess.run(
            [iconutil, "-c", "icns", str(iconset), "-o", str(destination)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0 or not destination.exists():
            detail = result.stderr.strip() or result.stdout.strip()
            raise RuntimeError(f"Unable to build macOS app icon: {detail}")


def refresh_icon_cache(app: Path) -> None:
    """Ask LaunchServices and the desktop icon services to reload the bundle icon."""
    try:
        os.utime(app, None)
    except OSError:
        pass
    lsregister = Path(
        "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
        "LaunchServices.framework/Support/lsregister"
    )
    killall = shutil.which("killall") or "/usr/bin/killall"
    commands = []
    if lsregister.exists():
        commands.append([str(lsregister), "-f", str(app)])
    commands.extend([killall, name] for name in ("Finder", "Dock", "iconservicesagent"))
    for command in commands:
        try:
            subprocess.run(command, capture_output=True, text=True, check=False, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
    time.sleep(1)


def install(destination: Path, *, refresh: bool = True) -> Path:
    app = destination / APP_NAME
    contents = app / "Contents"
    macos = contents / "MacOS"
    resources = contents / "Resources"
    macos.mkdir(parents=True, exist_ok=True)
    resources.mkdir(parents=True, exist_ok=True)
    build_icns(APP_ICON, resources / ICON_FILENAME)

    python = PROJECT_DIR / ".venv" / "bin" / "python"
    if not python.exists():
        python = Path(sys.executable).resolve()
    launcher = macos / "CodexBridge"
    launcher.write_text(
        "#!/bin/sh\n"
        f"cd {shlex.quote(str(PROJECT_DIR))}\n"
        f"exec {shlex.quote(str(python))} {shlex.quote(str(PROJECT_DIR / 'gui.py'))} \"$@\"\n",
        encoding="utf-8",
    )
    os.chmod(launcher, 0o755)

    info = {
        "CFBundleName": "Codex Bridge",
        "CFBundleDisplayName": "Codex Bridge",
        "CFBundleIdentifier": "com.copilot-chatgpt.gui",
        "CFBundleVersion": "1.0",
        "CFBundleShortVersionString": "1.0",
        "CFBundleExecutable": "CodexBridge",
        "CFBundleIconFile": ICON_FILENAME,
        "CFBundlePackageType": "APPL",
        "CFBundleInfoDictionaryVersion": "6.0",
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "12.0",
    }
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    if refresh and sys.platform == "darwin":
        refresh_icon_cache(app)
    return app


def main() -> int:
    if sys.platform != "darwin":
        print("This launcher helper is only for macOS.", file=sys.stderr)
        return 1
    destination = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else Path.home() / "Applications"
    destination.mkdir(parents=True, exist_ok=True)
    app = install(destination)
    print(f"Installed {app}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
