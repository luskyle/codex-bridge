#!/usr/bin/env python3
"""Install a Linux desktop launcher for the Qt control panel."""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
APP_ID = "codex-bridge"
APP_NAME = "Codex Bridge"
ICON_SOURCE = PROJECT_DIR / "assets" / f"{APP_ID}.svg"
GUI_MODULES = ("PySide6", "tomlkit", "yaml")
BRIDGE_MODULES = ("litellm", "tomlkit", "yaml")


def python_has_modules(python: Path, modules: tuple[str, ...]) -> bool:
    if not python.is_file():
        return False
    code = (
        "import importlib.util, sys\n"
        f"modules = {list(modules)!r}\n"
        "sys.exit(0 if all(importlib.util.find_spec(name) for name in modules) else 1)\n"
    )
    try:
        return subprocess.run([str(python), "-c", code], capture_output=True, check=False).returncode == 0
    except OSError:
        return False


def _unique(paths: list[Path]) -> list[Path]:
    seen: set[str] = set()
    result: list[Path] = []
    for path in paths:
        key = str(path)
        if key not in seen:
            seen.add(key)
            result.append(path)
    return result


def select_gui_python(explicit: str | None = None) -> Path:
    if explicit:
        python = Path(explicit).expanduser().absolute()
        if not python_has_modules(python, GUI_MODULES):
            raise RuntimeError(f"{python} cannot run the GUI (missing PySide6, tomlkit, or yaml).")
        return python
    candidates = [PROJECT_DIR / ".venv" / "bin" / "python", Path(sys.executable).absolute()]
    for python in _unique(candidates):
        if python_has_modules(python, GUI_MODULES):
            return python
    raise RuntimeError(
        "No Python environment with PySide6 was found. Run this script from the project "
        "virtualenv, or pass --python /path/to/python."
    )


def select_bridge_python(gui_python: Path, explicit: str | None = None) -> Path:
    if explicit:
        python = Path(explicit).expanduser().absolute()
        if not python_has_modules(python, BRIDGE_MODULES):
            raise RuntimeError(f"{python} cannot run bridge commands (missing litellm, tomlkit, or yaml).")
        return python
    candidates = [
        PROJECT_DIR / ".venv" / "bin" / "python",
        gui_python,
        Path(sys.executable).absolute(),
    ]
    for python in _unique(candidates):
        if python_has_modules(python, BRIDGE_MODULES):
            return python
    raise RuntimeError(
        "No Python environment with litellm was found. Install requirements.txt in the "
        "project virtualenv, or pass --bridge-python /path/to/python."
    )


def quote_desktop_exec_argument(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
    if any(char in value for char in ' \t\n"\'\\><~|&;$*?#()`'):
        escaped = f'"{escaped}"'
    return escaped.replace("%", "%%")


def render_launcher(gui_python: Path, bridge_python: Path, project_dir: Path = PROJECT_DIR) -> str:
    return (
        "#!/bin/sh\n"
        f"export CODEX_BRIDGE_PYTHON={shlex.quote(str(bridge_python))}\n"
        f"cd {shlex.quote(str(project_dir))} || exit 1\n"
        f"exec {shlex.quote(str(gui_python))} {shlex.quote(str(project_dir / 'gui.py'))} \"$@\"\n"
    )


def render_desktop_entry(launcher: Path, icon: Path) -> str:
    return "\n".join(
        [
            "[Desktop Entry]",
            "Type=Application",
            "Version=1.0",
            f"Name={APP_NAME}",
            "Comment=Local gateway control panel for DeepSeek and GitHub Copilot",
            f"Exec={quote_desktop_exec_argument(str(launcher))}",
            f"Icon={icon}",
            "Terminal=false",
            "Categories=Development;",
            "Keywords=Codex;Copilot;DeepSeek;Bridge;",
            "StartupNotify=true",
            f"StartupWMClass={APP_ID}",
            "",
        ]
    )


def install(home: Path, gui_python: Path, bridge_python: Path) -> dict[str, Path]:
    data_dir = home / ".local/share"
    applications = data_dir / "applications"
    icons = data_dir / "icons" / "hicolor" / "scalable" / "apps"
    launcher = data_dir / "copilot-chatgpt" / f"{APP_ID}-gui"
    desktop_file = applications / f"{APP_ID}.desktop"
    icon = icons / f"{APP_ID}.svg"

    applications.mkdir(parents=True, exist_ok=True)
    icons.mkdir(parents=True, exist_ok=True)
    launcher.parent.mkdir(parents=True, exist_ok=True)

    launcher.write_text(render_launcher(gui_python, bridge_python), encoding="utf-8")
    os.chmod(launcher, 0o755)
    icon.write_text(ICON_SOURCE.read_text(encoding="utf-8"), encoding="utf-8")
    os.chmod(icon, 0o644)
    desktop_file.write_text(render_desktop_entry(launcher, icon), encoding="utf-8")
    os.chmod(desktop_file, 0o644)

    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", str(applications)], capture_output=True, check=False)
    return {"launcher": launcher, "desktop": desktop_file, "icon": icon}


def uninstall(home: Path) -> None:
    data_dir = home / ".local/share"
    applications = data_dir / "applications"
    paths = [
        data_dir / "copilot-chatgpt" / f"{APP_ID}-gui",
        applications / f"{APP_ID}.desktop",
        data_dir / "icons" / "hicolor" / "scalable" / "apps" / f"{APP_ID}.svg",
    ]
    for path in paths:
        path.unlink(missing_ok=True)
    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", str(applications)], capture_output=True, check=False)


def main() -> int:
    if not sys.platform.startswith("linux"):
        print("This launcher helper is only for Linux.", file=sys.stderr)
        return 1
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", help="Python interpreter used to run the Qt GUI (needs PySide6)")
    parser.add_argument("--bridge-python", help="Python interpreter used for bridge commands (needs litellm)")
    parser.add_argument("--uninstall", action="store_true", help="Remove the desktop launcher and icon")
    args = parser.parse_args()
    try:
        home = Path.home()
        if args.uninstall:
            uninstall(home)
            print(f"Removed {APP_NAME} desktop launcher.")
            return 0
        gui_python = select_gui_python(args.python)
        bridge_python = select_bridge_python(gui_python, args.bridge_python)
        paths = install(home, gui_python, bridge_python)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(f"Installed {paths['desktop']}")
    print(f"GUI Python: {gui_python}")
    print(f"Bridge Python: {bridge_python}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
