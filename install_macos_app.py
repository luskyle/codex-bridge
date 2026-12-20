#!/usr/bin/env python3
"""Create a clickable macOS .app launcher for the Qt control panel."""

from __future__ import annotations

import os
import plistlib
import shlex
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
APP_NAME = "Codex Bridge.app"


def install(destination: Path) -> Path:
    app = destination / APP_NAME
    contents = app / "Contents"
    macos = contents / "MacOS"
    macos.mkdir(parents=True, exist_ok=True)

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
        "CFBundlePackageType": "APPL",
        "CFBundleInfoDictionaryVersion": "6.0",
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "12.0",
    }
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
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
