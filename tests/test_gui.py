import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
import gui


class GuiHelperTests(unittest.TestCase):
    def test_bridge_python_uses_explicit_override(self):
        with patch.dict(os.environ, {"CODEX_BRIDGE_PYTHON": "/custom/python"}), \
             patch.object(gui, "_python_has_modules", return_value=True) as check:
            self.assertEqual(gui.bridge_python(), "/custom/python")
        check.assert_called_once_with(Path("/custom/python"), ("litellm", "tomlkit", "yaml"))

    def test_deepseek_key_validation(self):
        self.assertTrue(gui.valid_deepseek_key("sk-abc123"))
        self.assertFalse(gui.valid_deepseek_key(""))
        self.assertFalse(gui.valid_deepseek_key("abc"))
        self.assertFalse(gui.valid_deepseek_key("sk-abc\nother"))

    def test_deepseek_key_round_trip_uses_restricted_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "deepseek.env"
            with patch.object(bridge, "DEEPSEEK_ENV", env):
                self.assertEqual(gui.read_deepseek_key(), "")
                gui.save_deepseek_key("sk-secret")
                self.assertEqual(gui.read_deepseek_key(), "sk-secret")
            self.assertEqual(env.stat().st_mode & 0o777, 0o600)

    def test_login_banner_line_is_parsed(self):
        match = gui.LOGIN_LINE.search(
            "Please visit https://github.com/login/device and enter code ABCD-1234 to authenticate."
        )
        self.assertIsNotNone(match)
        self.assertEqual(match.groups(), ("https://github.com/login/device", "ABCD-1234"))

    def test_load_catalog_handles_invalid_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = Path(directory) / "models.json"
            catalog.write_text(
                '{"models": [{"slug": "a", "display_name": "A"}, {"slug": "b", "visibility": "hide"}, {}]}'
            )
            with patch.object(bridge, "CATALOG_FILE", catalog):
                self.assertEqual(gui.load_catalog(), [("a", "A", "list"), ("b", "b", "hide")])


if __name__ == "__main__":
    unittest.main()
