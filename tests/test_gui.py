import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
import gui
import token_plan_media as media


class GuiHelperTests(unittest.TestCase):
    def test_media_settings_controls_are_exposed(self):
        self.assertTrue(hasattr(gui.MainWindow, "_build_media_page"))
        for name in (
            "media_image_model",
            "media_image_size",
            "media_image_count",
            "media_video_model",
            "media_video_resolution",
            "media_video_ratio",
            "media_video_duration",
            "media_tts_voice",
            "media_tts_format",
            "media_tts_sample_rate",
            "media_output_dir",
        ):
            self.assertIn(name, gui.MainWindow._build_media_page.__code__.co_names)

    def test_media_page_uses_themed_spinboxes_checkbox_and_status(self):
        source = Path(gui.__file__).read_text(encoding="utf-8")
        for selector in (
            "QSpinBox {{",
            "QSpinBox::up-arrow",
            "QCheckBox::indicator",
            "QCheckBox::indicator:checked",
            "QLabel#mediaStatus",
        ):
            self.assertIn(selector, source)
        self.assertTrue(gui.CHEVRON_UP.exists())
        self.assertTrue(gui.CHECK_ICON.exists())
        self.assertIn("_sync_media_field_widths", source)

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

    def test_parse_portable_keys_accepts_env_json_and_aliases(self):
        env_text = (
            "# local keys\n"
            "export API_GPT_DEEPSEEK='sk-deepseek'\n"
            "TOKEN_PLAN_API_KEY=\"sk-sp-token-plan\"\n"
            "ALIYUN_ACCESS_KEY_ID=test-ak\n"
            "ALIYUN_ACCESS_KEY_SECRET=test-secret\n"
            "UNRELATED=value\n"
        )
        self.assertEqual(
            gui.parse_portable_keys(env_text),
            {
                "API_GPT_DEEPSEEK": "sk-deepseek",
                "API_GPT_TOKEN_PLAN": "sk-sp-token-plan",
                "ALIBABA_CLOUD_ACCESS_KEY_ID": "test-ak",
                "ALIBABA_CLOUD_ACCESS_KEY_SECRET": "test-secret",
            },
        )
        json_text = '{"deepseek_api_key": "sk-deepseek", "token_plan_key": "sk-sp-token-plan"}'
        self.assertEqual(
            gui.parse_portable_keys(json_text),
            {
                "API_GPT_DEEPSEEK": "sk-deepseek",
                "API_GPT_TOKEN_PLAN": "sk-sp-token-plan",
            },
        )
        with self.assertRaises(ValueError):
            gui.parse_portable_keys("NO_EQUALS")
        with self.assertRaises(ValueError):
            gui.parse_portable_keys("# nothing\n")

    def test_import_portable_keys_updates_bridge_env_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            deepseek = root / "deepseek.env"
            token_plan = root / "token-plan.env"
            portable = root / "local-keys.env"
            portable.write_text(
                "API_GPT_DEEPSEEK=sk-deepseek\n"
                "API_GPT_TOKEN_PLAN=sk-sp-token-plan\n"
                "ALIBABA_CLOUD_ACCESS_KEY_ID=test-ak\n"
                "ALIBABA_CLOUD_ACCESS_KEY_SECRET=test-secret\n"
            )
            with patch.multiple(bridge, DEEPSEEK_ENV=deepseek, TOKEN_PLAN_ENV=token_plan):
                labels = gui.import_portable_keys(portable)
                self.assertEqual(
                    labels,
                    [
                        "DeepSeek API Key",
                        "Token Plan API Key",
                        "阿里云 AccessKey ID",
                        "阿里云 AccessKey Secret",
                    ],
                )
                self.assertEqual(gui.read_deepseek_key(), "sk-deepseek")
                self.assertEqual(gui.read_token_plan_key(), "sk-sp-token-plan")
                self.assertEqual(gui.read_aliyun_credentials(), ("test-ak", "test-secret"))

                partial = root / "partial.env"
                partial.write_text("API_GPT_DEEPSEEK=sk-new-deepseek\n")
                gui.import_portable_keys(partial)
                self.assertEqual(gui.read_deepseek_key(), "sk-new-deepseek")
                self.assertEqual(gui.read_token_plan_key(), "sk-sp-token-plan")

                invalid = root / "invalid.env"
                invalid.write_text("API_GPT_TOKEN_PLAN=sk-wrong-prefix\n")
                with self.assertRaises(ValueError):
                    gui.import_portable_keys(invalid)
                self.assertEqual(gui.read_token_plan_key(), "sk-sp-token-plan")
            self.assertEqual(deepseek.stat().st_mode & 0o777, 0o600)
            self.assertEqual(token_plan.stat().st_mode & 0o777, 0o600)

    def test_export_portable_keys_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            deepseek = root / "deepseek.env"
            token_plan = root / "token-plan.env"
            exported = root / "local-keys.env"
            with patch.multiple(bridge, DEEPSEEK_ENV=deepseek, TOKEN_PLAN_ENV=token_plan):
                gui.save_deepseek_key("sk-deepseek")
                gui.save_token_plan_key("sk-sp-token-plan")
                gui.save_aliyun_credentials("test-ak", "test-secret")
                labels = gui.export_portable_keys(exported)
                self.assertIn("DeepSeek API Key", labels)
                self.assertIn("Token Plan API Key", labels)
                self.assertEqual(exported.stat().st_mode & 0o777, 0o600)
                content = exported.read_text()
                self.assertIn("API_GPT_DEEPSEEK=sk-deepseek\n", content)
                self.assertIn("API_GPT_TOKEN_PLAN=sk-sp-token-plan\n", content)
                self.assertIn("ALIBABA_CLOUD_ACCESS_KEY_ID=test-ak\n", content)
                self.assertIn("ALIBABA_CLOUD_ACCESS_KEY_SECRET=test-secret\n", content)

                fresh = root / "fresh"
                fresh_deepseek = fresh / "deepseek.env"
                fresh_token_plan = fresh / "token-plan.env"
                with patch.multiple(
                    bridge, DEEPSEEK_ENV=fresh_deepseek, TOKEN_PLAN_ENV=fresh_token_plan
                ):
                    gui.import_portable_keys(exported)
                    self.assertEqual(gui.current_portable_keys(), gui.parse_portable_keys(content))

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

    def test_model_groups_classify_models_by_provider(self):
        self.assertEqual(gui.model_group("deepseek-flash", "DeepSeek-Flash"), "DeepSeek")
        self.assertEqual(gui.model_group("deepseek-next", "deepseek-next"), "DeepSeek")
        self.assertEqual(gui.model_group("token-plan-auto", "Token Plan auto"), "Token Plan")
        self.assertEqual(gui.model_group("token-plan-glm", "glm"), "Token Plan")
        self.assertEqual(gui.model_group("gpt-5", "Copilot GPT-5"), "GitHub Copilot")
        self.assertEqual(gui.model_group("deepseek-v3", "Copilot DeepSeek-V3"), "GitHub Copilot")
        self.assertEqual(gui.model_group("custom", "Custom"), "其他")

        visible = [
            ("deepseek-flash", "DeepSeek-Flash", "list"),
            ("token-plan-auto", "Token Plan auto", "list"),
            ("gpt-5", "Copilot GPT-5", "list"),
            ("custom", "Custom", "list"),
            ("deepseek-next", "deepseek-next", "list"),
            ("token-plan-glm", "glm", "list"),
        ]
        grouped = gui.group_models(visible)
        self.assertEqual(
            [(group, [slug for slug, _ in items]) for group, items in grouped],
            [
                ("DeepSeek", ["deepseek-flash", "deepseek-next"]),
                ("Token Plan", ["token-plan-auto", "token-plan-glm"]),
                ("GitHub Copilot", ["gpt-5"]),
                ("其他", ["custom"]),
            ],
        )

    def test_model_family_groups_vendor_models(self):
        self.assertEqual(gui.model_family("Token Plan", "token-plan-qwen3.8-max"), "Qwen")
        self.assertEqual(gui.model_family("Token Plan", "qwen3.8-max"), "Qwen")
        self.assertEqual(gui.model_family("Token Plan", "token-plan-glm-5.4"), "GLM")
        self.assertEqual(gui.model_family("Token Plan", "token-plan-deepseek-v4-pro"), "DeepSeek")
        self.assertEqual(gui.model_family("Token Plan", "token-plan-auto"), "自动")
        self.assertEqual(gui.model_family("Token Plan", "token-plan-future-model"), "其他")
        self.assertEqual(
            gui.model_family("GitHub Copilot", "claude-sonnet-4", "Copilot Claude Sonnet 4"),
            "Anthropic Claude",
        )
        self.assertEqual(gui.model_family("GitHub Copilot", "gpt-5-codex"), "OpenAI GPT")
        self.assertEqual(gui.model_family("GitHub Copilot", "o3-mini"), "OpenAI GPT")
        self.assertEqual(gui.model_family("GitHub Copilot", "gemini-3-pro"), "Google Gemini")
        self.assertEqual(gui.model_family("GitHub Copilot", "grok-code-fast-1"), "xAI Grok")
        self.assertEqual(gui.model_family("GitHub Copilot", "deepseek-v3"), "DeepSeek")
        self.assertEqual(gui.model_family("GitHub Copilot", "raptor-mini"), "其他")
        self.assertEqual(gui.model_family("DeepSeek", "deepseek-flash"), "")


if __name__ == "__main__":
    unittest.main()
