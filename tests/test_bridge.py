import copy
import json
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

import bridge


def model(slug="test-model", endpoint="/responses"):
    return {
        "id": slug,
        "name": "Test",
        "model_picker_enabled": True,
        "policy": {"state": "enabled"},
        "supported_endpoints": [endpoint],
        "capabilities": {
            "type": "chat",
            "limits": {"max_prompt_tokens": 12345},
            "supports": {
                "streaming": True,
                "tool_calls": True,
                "reasoning_effort": ["low", "high"],
                "vision": False,
                "parallel_tool_calls": False,
            },
        },
    }


class ModelTests(unittest.TestCase):
    def test_redirect_is_rejected(self):
        with self.assertRaises(urllib.error.HTTPError):
            bridge.NoRedirect().redirect_request(
                Mock(full_url=bridge.MODEL_URL), None, 302, "", {}, "https://example.com/"
            )

    def test_selects_only_enabled_chat_with_tools_streaming_and_endpoint(self):
        examples = [model("ok"), model("grok-4.7")]
        for field in ("policy", "model_picker_enabled", "capabilities", "supported_endpoints"):
            item = model(field)
            if field == "policy":
                item[field] = {"state": "disabled"}
            elif field == "capabilities":
                item[field]["supports"]["tool_calls"] = False
            else:
                item[field] = False if field == "model_picker_enabled" else ["/embeddings"]
            examples.append(item)
        self.assertEqual([x["id"] for x in bridge.eligible_models(examples)], ["ok"])
        with self.assertRaises(ValueError):
            bridge.eligible_models(examples[1:])

    def test_native_and_chat_metadata_are_explicit(self):
        native = bridge.deployment(model())
        chat = bridge.deployment(model(endpoint="/chat/completions"))
        self.assertEqual(native["model_info"]["mode"], "responses")
        self.assertEqual(chat["model_info"]["mode"], "chat")
        self.assertEqual(chat["litellm_params"]["allowed_openai_params"], ["reasoning_effort"])
        self.assertEqual(native["model_info"]["supported_reasoning_efforts"], ["low", "high"])
        entry = bridge.catalog_entry(model(), 100)
        self.assertEqual(entry["context_window"], 12345)
        self.assertEqual(entry["input_modalities"], ["text"])
        self.assertTrue(entry["base_instructions"])

    def test_merge_preserves_user_routes_and_old_sessions_and_is_idempotent(self):
        config = {"model_list": [
            {"model_name": "deepseek-flash", "litellm_params": {"model": "openai/deepseek-flash"}},
            {"model_name": "retired", "litellm_params": {"model": "github_copilot/retired"}},
            {"model_name": "custom", "litellm_params": {"model": "other/custom"}},
        ]}
        catalog = {"models": [{"slug": "deepseek-flash"}, {"slug": "retired"}, {"slug": "custom"}]}
        before = copy.deepcopy((config, catalog))
        result = bridge.merge(config, catalog, {}, [model(), model("custom")])
        routes, entries, state = result
        self.assertEqual((config, catalog), before)
        self.assertEqual(routes["model_list"][0], config["model_list"][0])
        self.assertEqual(routes["model_list"][2], config["model_list"][2])
        self.assertEqual(entries["models"][1]["visibility"], "hide")
        self.assertEqual(state["models"], ["retired", "test-model"])
        self.assertEqual(bridge.merge(routes, entries, state, [model(), model("custom")]), result)

    def test_empty_or_malformed_response_does_not_replace_configuration(self):
        config = {"model_list": []}
        catalog = {"models": []}
        with self.assertRaises(ValueError):
            bridge.merge(config, catalog, {}, [])
        with self.assertRaises(ValueError):
            bridge.merge(config, catalog, {"models": "invalid"}, [model()])


class SyncTests(unittest.TestCase):
    def test_failed_restart_restores_all_files_and_restarts_old_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg, cat, state = (root / name for name in ("config.yaml", "models.json", "state.json"))
            cfg.write_text("model_list: []\n")
            cat.write_text('{"models": []}')
            originals = (cfg.read_text(), cat.read_text())
            error = subprocess.CalledProcessError(1, ["systemctl"])
            with patch.multiple(bridge, CONFIG_FILE=cfg, CATALOG_FILE=cat, STATE_FILE=state), \
                 patch.object(bridge, "fetch_models", return_value=[model()]), \
                 patch.object(bridge, "client_busy", return_value=False), \
                 patch.object(bridge.subprocess, "run", return_value=Mock(returncode=1)), \
                 patch.object(bridge, "systemctl", side_effect=[error, None]) as ctl:
                with self.assertRaises(subprocess.CalledProcessError):
                    bridge.sync_locked()
            self.assertEqual((cfg.read_text(), cat.read_text()), originals)
            self.assertFalse(state.exists())
            self.assertEqual(ctl.call_count, 2)

    def test_active_client_defers_without_writing(self):
        with patch.object(bridge, "fetch_models", return_value=[model()]), \
             patch.object(bridge, "client_busy", return_value=True), \
             patch.object(bridge, "atomic_write") as write:
            bridge.sync_locked()
        write.assert_not_called()

    def test_restart_is_not_attempted_if_a_client_appears_mid_update(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg, cat, state = (root / name for name in ("config.yaml", "models.json", "state.json"))
            cfg.write_text("model_list: []\n")
            cat.write_text(json.dumps({"models": []}))
            with patch.multiple(bridge, CONFIG_FILE=cfg, CATALOG_FILE=cat, STATE_FILE=state), \
                 patch.object(bridge, "fetch_models", return_value=[model()]), \
                 patch.object(bridge, "client_busy", side_effect=[False, True]), \
                 patch.object(bridge.subprocess, "run", return_value=Mock(returncode=1)), \
                 patch.object(bridge, "systemctl") as ctl:
                with self.assertRaises(RuntimeError):
                    bridge.sync_locked()
            ctl.assert_not_called()
            self.assertFalse(state.exists())


class SetupTests(unittest.TestCase):
    def test_setup_preserves_existing_codex_settings_and_existing_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            codex = root / ".codex"
            config = root / ".config/copilot-chatgpt"
            units = root / ".config/systemd/user"
            codex.mkdir(parents=True)
            (config / "github-token").mkdir(parents=True)
            (codex / "config.toml").write_text('model = "deepseek-flash"\n[projects.example]\ntrust_level = "trusted"\n')
            catalog = codex / "models.json"
            catalog.write_text(json.dumps({"models": [{"slug": "deepseek-flash"}, {"slug": "deepseek-v4-pro"}]}))
            token = config / "github-token/access-token"
            token.write_text("test-token")
            env = config / "service.env"
            env.write_text("LITELLM_MASTER_KEY=test-key\n")
            deepseek = config / "deepseek.env"
            deepseek.write_text("API_GPT_DEEPSEEK=test-key\n")
            paths = {
                "CODEX": codex, "CONFIG": config, "CONFIG_FILE": config / "config.yaml",
                "CATALOG_FILE": catalog, "TOKEN_FILE": token, "ENV_FILE": env,
                "DEEPSEEK_ENV": deepseek, "SERVICE_FILE": units / "copilot-chatgpt.service",
                "SYNC_SERVICE": units / "copilot-chatgpt-sync.service",
                "TIMER_FILE": units / "copilot-chatgpt-sync.timer",
            }
            with patch.multiple(bridge, **paths), \
                 patch.object(bridge, "client_busy", return_value=False), \
                 patch.object(bridge, "fetch_models", return_value=[model()]), \
                 patch.object(bridge, "sync", return_value=True), \
                 patch.object(bridge, "systemctl"), \
                 patch.object(bridge, "wait_ready"), \
                 patch.object(bridge.subprocess, "run", return_value=Mock(returncode=0, stderr="")):
                bridge.setup()
            doc = bridge.tomlkit.parse((codex / "config.toml").read_text())
            self.assertEqual(doc["projects"]["example"]["trust_level"], "trusted")
            self.assertEqual(doc["model_provider"], "local_router")
            self.assertEqual(deepseek.read_text(), "API_GPT_DEEPSEEK=test-key\n")
            self.assertIn("EnvironmentFile=%h/.config/copilot-chatgpt/service.env", paths["SERVICE_FILE"].read_text())
            self.assertTrue((codex / "backup-copilot-chatgpt/config-before-bridge.toml").exists())


if __name__ == "__main__":
    unittest.main()
