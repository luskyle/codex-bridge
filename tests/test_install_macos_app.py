import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import install_macos_app


@unittest.skipUnless(sys.platform == "darwin", "macOS app bundle test")
class MacOSAppTests(unittest.TestCase):
    def test_install_builds_icns_and_declares_bundle_icon(self):
        with tempfile.TemporaryDirectory() as directory:
            app = install_macos_app.install(Path(directory), refresh=False)
            resources = app / "Contents" / "Resources"
            icon = resources / install_macos_app.ICON_FILENAME
            self.assertTrue(icon.exists())
            self.assertGreater(icon.stat().st_size, 0)
            info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
            self.assertEqual(info["CFBundleIconFile"], install_macos_app.ICON_FILENAME)
            launcher = app / "Contents" / "MacOS" / "CodexBridge"
            self.assertIn("gui.py", launcher.read_text(encoding="utf-8"))

    def test_refresh_icon_cache_registers_bundle_and_restarts_ui_services(self):
        app = Path("/tmp/Codex Bridge.app")
        with patch.object(install_macos_app.subprocess, "run", return_value=Mock(returncode=0)) as run, \
             patch.object(install_macos_app.time, "sleep"):
            install_macos_app.refresh_icon_cache(app)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertTrue(any(command[-2:] == ["-f", str(app)] and command[0].endswith("lsregister") for command in commands))
        for name in ("Finder", "Dock", "iconservicesagent"):
            self.assertTrue(any(command[-1] == name and command[0].endswith("killall") for command in commands))


if __name__ == "__main__":
    unittest.main()
