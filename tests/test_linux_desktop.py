import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import install_linux_desktop as desktop


class LinuxDesktopTests(unittest.TestCase):
    def test_render_desktop_entry_quotes_exec_and_sets_icon(self):
        launcher = Path("/home/me/My Apps/codex-bridge-gui")
        icon = Path("/home/me/.local/share/icons/hicolor/scalable/apps/codex-bridge.svg")
        content = desktop.render_desktop_entry(launcher, icon)
        self.assertIn("[Desktop Entry]", content)
        self.assertIn("Type=Application", content)
        self.assertIn("Name=Codex Bridge", content)
        self.assertIn('Exec="/home/me/My Apps/codex-bridge-gui"', content)
        self.assertIn(f"Icon={icon}", content)
        self.assertIn("Terminal=false", content)
        self.assertIn("StartupWMClass=codex-bridge", content)
        self.assertEqual(desktop.quote_desktop_exec_argument("100% ready"), '"100%% ready"')

    def test_render_launcher_sets_bridge_python_and_execs_gui(self):
        launcher = desktop.render_launcher(
            Path("/opt/conda/bin/python"),
            Path("/srv/venv/bin/python"),
            Path("/tmp/My Project"),
        )
        self.assertTrue(launcher.startswith("#!/bin/sh\n"))
        self.assertIn("CODEX_BRIDGE_PYTHON=/srv/venv/bin/python", launcher)
        self.assertIn("cd '/tmp/My Project' || exit 1", launcher)
        self.assertIn("exec /opt/conda/bin/python '/tmp/My Project/gui.py' \"$@\"", launcher)

    def test_install_writes_launcher_desktop_and_icon(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            gui_python = Path("/opt/conda/bin/python")
            bridge_python = Path("/srv/venv/bin/python")
            with patch.object(desktop.shutil, "which", return_value=None):
                paths = desktop.install(home, gui_python, bridge_python)
            self.assertEqual(paths["launcher"], home / ".local/share/copilot-chatgpt/codex-bridge-gui")
            self.assertEqual(paths["desktop"], home / ".local/share/applications/codex-bridge.desktop")
            self.assertEqual(
                paths["icon"],
                home / ".local/share/icons/hicolor/scalable/apps/codex-bridge.svg",
            )
            self.assertEqual(paths["launcher"].stat().st_mode & 0o777, 0o755)
            self.assertEqual(paths["desktop"].stat().st_mode & 0o777, 0o644)
            desktop_text = paths["desktop"].read_text()
            self.assertIn(f"Exec={paths['launcher']}", desktop_text)
            self.assertIn(f"Icon={paths['icon']}", desktop_text)
            self.assertIn("CODEX_BRIDGE_PYTHON=/srv/venv/bin/python", paths["launcher"].read_text())
            self.assertTrue(paths["icon"].read_text().startswith("<svg"))
            with patch.object(desktop.shutil, "which", return_value=None):
                desktop.uninstall(home)
            self.assertFalse(paths["desktop"].exists())
            self.assertFalse(paths["launcher"].exists())
            self.assertFalse(paths["icon"].exists())

    def test_select_python_prefers_explicit_interpreter(self):
        with patch.object(desktop, "python_has_modules", return_value=True) as check:
            gui = desktop.select_gui_python("/opt/conda/bin/python")
            bridge = desktop.select_bridge_python(gui, "/srv/venv/bin/python")
        self.assertEqual(gui, Path("/opt/conda/bin/python").absolute())
        self.assertEqual(bridge, Path("/srv/venv/bin/python").absolute())
        self.assertEqual(check.call_count, 2)


if __name__ == "__main__":
    unittest.main()
