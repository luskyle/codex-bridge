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

    def test_token_plan_key_validation_and_round_trip(self):
        self.assertTrue(gui.valid_token_plan_key("sk-sp-abc123"))
        self.assertFalse(gui.valid_token_plan_key("sk-abc123"))
        self.assertFalse(gui.valid_token_plan_key("sk-sp-"))
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "token-plan.env"
            with patch.object(bridge, "TOKEN_PLAN_ENV", env):
                self.assertEqual(gui.read_token_plan_key(), "")
                gui.save_token_plan_key("sk-sp-secret")
                self.assertEqual(gui.read_token_plan_key(), "sk-sp-secret")
            self.assertEqual(env.read_text(), "API_GPT_TOKEN_PLAN=sk-sp-secret\n")
            self.assertEqual(env.stat().st_mode & 0o777, 0o600)

    def test_aliyun_access_key_round_trip_preserves_token_plan_key(self):
        self.assertTrue(gui.valid_aliyun_credentials("test-ak", "test-secret"))
        self.assertFalse(gui.valid_aliyun_credentials("test-ak", ""))
        self.assertFalse(gui.valid_aliyun_credentials("test-ak", "bad\nsecret"))
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "token-plan.env"
            env.write_text("API_GPT_TOKEN_PLAN=sk-sp-secret\n")
            with patch.object(bridge, "TOKEN_PLAN_ENV", env):
                gui.save_aliyun_credentials("test-ak", "test-secret")
                self.assertEqual(gui.read_aliyun_credentials(), ("test-ak", "test-secret"))
                gui.save_token_plan_key("sk-sp-new")
                self.assertEqual(gui.read_token_plan_key(), "sk-sp-new")
                self.assertEqual(gui.read_aliyun_credentials(), ("test-ak", "test-secret"))
            self.assertIn("ALIBABA_CLOUD_ACCESS_KEY_ID=test-ak\n", env.read_text())
            self.assertIn("ALIBABA_CLOUD_ACCESS_KEY_SECRET=test-secret\n", env.read_text())

    def test_login_banner_line_is_parsed(self):
        match = gui.LOGIN_LINE.search(
            "Please visit https://github.com/login/device and enter code ABCD-1234 to authenticate."
        )
        self.assertIsNotNone(match)
        self.assertEqual(match.groups(), ("https://github.com/login/device", "ABCD-1234"))

    def test_speed_series_seeds_recent_and_appends_live_samples(self):
        series = gui.SpeedSeries(limit=4)
        snapshot = {
            "speed": {
                "recent": [
                    {"completed_at": 1000, "tokens_per_second": 40.0},
                    {"completed_at": 1010, "tokens_per_second": 60.0},
                ],
                "latest": {"completed_at": 1010, "tokens_per_second": 60.0},
            }
        }
        self.assertTrue(series.update(snapshot, now=1020))
        self.assertEqual(series.points(), [(1000.0, 40.0), (1010.0, 60.0), (1020.0, 60.0)])
        self.assertTrue(series.update(snapshot, now=1030))
        self.assertTrue(series.update(snapshot, now=1040))
        self.assertEqual(
            series.points(),
            [(1010.0, 60.0), (1020.0, 60.0), (1030.0, 60.0), (1040.0, 60.0)],
        )
        self.assertFalse(series.update({"speed": None}, now=1050))
        self.assertFalse(series.update(None, now=1050))
        self.assertEqual(series.points()[-1], (1040.0, 60.0))

    def test_speed_series_ignores_invalid_measurements(self):
        series = gui.SpeedSeries()
        self.assertFalse(series.update({}, now=100))
        self.assertFalse(
            series.update(
                {
                    "speed": {
                        "recent": [{"completed_at": "bad", "tokens_per_second": 10}],
                        "latest": {"tokens_per_second": None},
                    }
                },
                now=100,
            )
        )
        self.assertEqual(series.points(), [])

    def test_speed_stats_report_latest_peak_and_active_average(self):
        self.assertEqual(gui._speed_stats([]), (0.0, 0.0, 0.0))
        latest, peak, average = gui._speed_stats([(1, 0), (2, 40), (3, 60), (4, 0)])
        self.assertEqual(latest, 0.0)
        self.assertEqual(peak, 60.0)
        self.assertEqual(average, 50.0)
        latest, peak, average = gui._speed_stats([(1, 0), (2, 0)])
        self.assertEqual((latest, peak, average), (0.0, 0.0, 0.0))

    def test_heatmap_levels_cap_at_500(self):
        self.assertEqual(gui._heatmap_level(0), 0)
        self.assertEqual(gui._heatmap_level(50), 1)
        self.assertEqual(gui._heatmap_level(100), 1)
        self.assertEqual(gui._heatmap_level(101), 2)
        self.assertEqual(gui._heatmap_level(500), 5)
        self.assertEqual(gui._heatmap_level(501), 6)
        self.assertEqual(gui._heatmap_level(9999), 6)

    def test_nice_ceiling_rounds_up(self):
        self.assertEqual(gui._nice_ceiling(0), 10.0)
        self.assertEqual(gui._nice_ceiling(7), 10.0)
        self.assertEqual(gui._nice_ceiling(12), 20.0)
        self.assertEqual(gui._nice_ceiling(51), 100.0)
        self.assertEqual(gui._nice_ceiling(120), 200.0)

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
