import copy
import json
import os
import plistlib
import shutil
import subprocess
import sys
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

    def test_token_plan_routes_and_catalog_entries_use_documented_metadata(self):
        route = bridge.token_plan_route("qwen3.8-max")
        self.assertEqual(route["model_name"], "token-plan-qwen3.8-max")
        self.assertEqual(route["litellm_params"]["model"], "openai/qwen3.8-max")
        self.assertEqual(route["litellm_params"]["api_base"], bridge.TOKEN_PLAN_BASE_URL)
        self.assertEqual(route["litellm_params"]["api_key"], "os.environ/API_GPT_TOKEN_PLAN")
        self.assertEqual(route["model_info"]["mode"], "responses")
        self.assertEqual(route["model_info"]["supported_endpoints"], ["/v1/responses"])
        self.assertEqual(route["model_info"]["supported_reasoning_efforts"], ["low", "medium", "xhigh"])
        self.assertTrue(route["model_info"]["supports_vision"])
        self.assertFalse(route["model_info"]["supports_parallel_function_calling"])

        entry = bridge.token_plan_catalog_entry("qwen3.8-max")
        self.assertEqual(entry["slug"], "token-plan-qwen3.8-max")
        self.assertEqual(entry["display_name"], "Token Plan qwen3.8-max")
        self.assertEqual(entry["context_window"], 983616)
        self.assertEqual(entry["default_reasoning_level"], "xhigh")
        self.assertEqual(entry["shell_type"], "default")
        self.assertEqual(entry["input_modalities"], ["text", "image"])
        self.assertFalse(entry["supports_parallel_tool_calls"])
        self.assertFalse(entry["supports_reasoning_summaries"])
        self.assertFalse(entry["supports_reasoning_summary_parameter"])
        self.assertFalse(entry["support_verbosity"])
        self.assertEqual(entry["truncation_policy"], {"mode": "bytes", "limit": 10000})

        text_only = bridge.token_plan_catalog_entry("auto")
        self.assertEqual(text_only["input_modalities"], ["text"])
        self.assertFalse(text_only["supports_image_detail_original"])

    def test_token_plan_key_validation(self):
        self.assertTrue(bridge.valid_token_plan_key("sk-sp-abc123"))
        self.assertFalse(bridge.valid_token_plan_key(""))
        self.assertFalse(bridge.valid_token_plan_key("sk-sp-"))
        self.assertFalse(bridge.valid_token_plan_key("sk-abc123"))
        self.assertFalse(bridge.valid_token_plan_key("sk-sp-abc\nother"))

    def test_ensure_token_plan_models_adds_missing_routes_and_catalog_entries(self):
        config = {"model_list": [{"model_name": "custom", "litellm_params": {"model": "other/custom"}}]}
        catalog = {"models": [{"slug": "custom", "display_name": "Custom"}]}
        bridge.ensure_token_plan_models(config, catalog)
        routes = {route["model_name"]: route for route in config["model_list"]}
        entries = {entry["slug"]: entry for entry in catalog["models"]}
        self.assertIn("custom", routes)
        self.assertIn("custom", entries)
        self.assertEqual(len(routes), 1 + len(bridge.TOKEN_PLAN_MODELS))
        self.assertEqual(len(entries), 1 + len(bridge.TOKEN_PLAN_MODELS))
        self.assertEqual(
            routes["token-plan-deepseek-v4-pro"]["litellm_params"]["model"],
            "openai/deepseek-v4-pro",
        )
        snapshot = copy.deepcopy((config, catalog))
        bridge.ensure_token_plan_models(config, catalog)
        self.assertEqual((config, catalog), snapshot)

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


def model_list_response(*ids):
    return json.dumps({"data": [{"id": name} for name in ids]}).encode("utf-8")


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        return self.body[:size] if size >= 0 else self.body


class ProviderModelTests(unittest.TestCase):
    def test_fetch_model_ids_filters_non_chat_and_rejects_empty(self):
        opener = Mock()
        opener.open.return_value = FakeResponse(
            model_list_response(
                "qwen3.8-max",
                "text-embedding-v4",
                "gpt-4o-audio-preview",
                "wan2.7-image",
                "wan2.7-image-pro",
                "qwen-image-3.0-pro",
                "wan3.0-video",
                "happywan",
                "happyhorse-1.1-t2v",
                "qwen-audio-3.0-tts-plus",
                "qwen-audio-3.0-asr-flash",
                "qwen-audio-3.0-realtime-plus",
                "decision-model",
                "qwen3.8-max",
                "qwen-next",
            )
        )
        with patch.object(bridge.urllib.request, "build_opener", return_value=opener):
            ids = bridge.fetch_model_ids("https://example.test/models", "sk-test", "Test")
        self.assertEqual(ids, ["qwen3.8-max", "qwen-next"])
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer sk-test")
        opener.open.return_value = FakeResponse(model_list_response("text-embedding-v4"))
        with patch.object(bridge.urllib.request, "build_opener", return_value=opener):
            with self.assertRaises(ValueError):
                bridge.fetch_model_ids("https://example.test/models", "sk-test", "Test")

    def test_discover_provider_models_reads_saved_keys_and_skips_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            deepseek = root / "deepseek.env"
            token_plan = root / "token-plan.env"
            deepseek.write_text("API_GPT_DEEPSEEK=sk-deepseek\n")
            token_plan.write_text("API_GPT_TOKEN_PLAN=sk-sp-token-plan\n")
            calls = {}

            def fake_fetch(url, key, label):
                calls[label] = (url, key)
                if label == "Token Plan":
                    raise ValueError("temporary failure")
                return ["deepseek-next"]

            with patch.multiple(bridge, DEEPSEEK_ENV=deepseek, TOKEN_PLAN_ENV=token_plan), \
                 patch.dict(os.environ, {}, clear=True), \
                 patch.object(bridge, "fetch_model_ids", side_effect=fake_fetch):
                result = bridge.discover_provider_models()
        self.assertEqual(result, {"deepseek": ["deepseek-next"], "token_plan": None})
        self.assertEqual(
            calls["DeepSeek"],
            (bridge.DEEPSEEK_BASE_URL + "/models", "sk-deepseek"),
        )
        self.assertEqual(
            calls["Token Plan"],
            (bridge.TOKEN_PLAN_BASE_URL + "/models", "sk-sp-token-plan"),
        )

    def test_ensure_deepseek_models_adds_discovers_and_hides_stale_models(self):
        config = {"model_list": []}
        catalog = {"models": []}
        bridge.ensure_deepseek_models(config, catalog, ["deepseek-flash", "deepseek-next"])
        routes = {route["model_name"]: route for route in config["model_list"]}
        entries = {entry["slug"]: entry for entry in catalog["models"]}
        self.assertEqual(set(routes), {"deepseek-flash", "deepseek-next"})
        self.assertEqual(routes["deepseek-next"]["litellm_params"]["api_base"], bridge.DEEPSEEK_BASE_URL)
        self.assertEqual(routes["deepseek-next"]["litellm_params"]["model"], "openai/deepseek-next")
        self.assertEqual(entries["deepseek-next"]["visibility"], "list")
        self.assertEqual(entries["deepseek-next"]["display_name"], "deepseek-next")

        bridge.ensure_deepseek_models(config, catalog, ["deepseek-flash"])
        entries = {entry["slug"]: entry for entry in catalog["models"]}
        self.assertEqual(entries["deepseek-next"]["visibility"], "hide")
        self.assertIn("deepseek-next", {route["model_name"] for route in config["model_list"]})

        bridge.ensure_deepseek_models(config, catalog)
        entries = {entry["slug"]: entry for entry in catalog["models"]}
        self.assertEqual(set(entries), {"deepseek-flash", "deepseek-v4-pro", "deepseek-next"})
        self.assertEqual(entries["deepseek-v4-pro"]["visibility"], "list")

    def test_ensure_token_plan_models_uses_discovered_list_and_hides_missing(self):
        config = {"model_list": []}
        catalog = {"models": []}
        bridge.ensure_token_plan_models(config, catalog)
        bridge.ensure_token_plan_models(config, catalog, ["qwen3.8-max", "glm-6"])
        entries = {entry["slug"]: entry for entry in catalog["models"]}
        self.assertEqual(entries["token-plan-qwen3.8-max"]["visibility"], "list")
        self.assertEqual(entries["token-plan-glm-6"]["visibility"], "list")
        self.assertEqual(entries["token-plan-glm-6"]["display_name"], "Token Plan glm-6")
        self.assertEqual(entries["token-plan-auto"]["visibility"], "hide")
        routes = {route["model_name"]: route for route in config["model_list"]}
        self.assertEqual(routes["token-plan-glm-6"]["litellm_params"]["model"], "openai/glm-6")
        self.assertEqual(len(routes), len(bridge.TOKEN_PLAN_MODELS) + 1)


class ToolCallRepairConfigTests(unittest.TestCase):
    def test_enable_adds_callback_without_clobbering_existing_callbacks(self):
        config = {}
        bridge.enable_tool_call_repair(config)
        self.assertEqual(config, {"litellm_settings": {"callbacks": [bridge.TOOL_CALL_REPAIR_CALLBACK]}})
        bridge.enable_tool_call_repair(config)
        self.assertEqual(config["litellm_settings"]["callbacks"], [bridge.TOOL_CALL_REPAIR_CALLBACK])

        config = {"litellm_settings": {"callbacks": "existing.callback"}}
        bridge.enable_tool_call_repair(config)
        self.assertEqual(
            config["litellm_settings"]["callbacks"],
            ["existing.callback", bridge.TOOL_CALL_REPAIR_CALLBACK],
        )
        with self.assertRaises(ValueError):
            bridge.enable_tool_call_repair({"litellm_settings": {"callbacks": 1}})


class ClientBusyTests(unittest.TestCase):
    def test_macos_process_detection_matches_codex_and_chatgpt_helpers(self):
        lines = [
            f"{os.getpid()} S /usr/bin/python3 bridge.py",
            "101 Z /Applications/ChatGPT.app/Contents/MacOS/ChatGPT",
            "102 S /usr/bin/other --flag",
        ]
        self.assertFalse(bridge.macos_process_busy(lines))
        self.assertTrue(bridge.macos_process_busy(lines + ["103 S /usr/local/bin/codex app-server"]))
        self.assertTrue(bridge.macos_process_busy(lines + [
            "104 S /Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex serve",
        ]))
        self.assertTrue(bridge.macos_process_busy(lines + [
            "105 S /Applications/Codex.app/Contents/MacOS/Codex (Aperitif) --type=renderer",
        ]))

    def test_macos_client_busy_checks_established_connections(self):
        results = [Mock(returncode=0, stdout=""), Mock(returncode=0, stdout="4321\n")]
        with patch.object(bridge.subprocess, "run", side_effect=results) as run:
            self.assertTrue(bridge.macos_client_busy())
        self.assertIn("-sTCP:ESTABLISHED", run.call_args_list[1].args[0])


class SyncTests(unittest.TestCase):
    def test_plugin_refresh_detects_source_copy_and_marker_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "plugin.txt").write_text("plugin")
            marketplace = root / "installed"
            shutil.copytree(source, marketplace)
            marker = root / "codex-plugin.sha256"
            self.assertTrue(bridge.plugins_need_refresh(source, marketplace, marker))
            marker.write_text("stale")
            self.assertTrue(bridge.plugins_need_refresh(source, marketplace, marker))
            marker.write_text(bridge._plugin_fingerprint(source))
            self.assertFalse(bridge.plugins_need_refresh(source, marketplace, marker))
            (source / "plugin.txt").write_text("changed")
            self.assertTrue(bridge.plugins_need_refresh(source, marketplace, marker))
            shutil.rmtree(marketplace)
            self.assertTrue(bridge.plugins_need_refresh(source, marketplace, marker))

    def test_plugin_config_registration_is_idempotent_and_preserves_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            codex = root / ".codex"
            codex.mkdir()
            config = codex / "config.toml"
            config.write_text('model = "keep"\n[plugins."copilot-usage@codex-copilot-deepseek"]\nenabled = true\n')
            marketplace = root / "marketplace"
            marketplace.mkdir()
            with patch.multiple(bridge, CODEX=codex):
                bridge.ensure_codex_plugin_config(marketplace)
                first = config.read_text()
                bridge.ensure_codex_plugin_config(marketplace)
                self.assertEqual(config.read_text(), first)
            doc = bridge.tomlkit.parse(first)
            self.assertEqual(doc["model"], "keep")
            self.assertTrue(doc["plugins"]["codex-bridge@codex-copilot-deepseek"]["enabled"])
            self.assertNotIn("copilot-usage@codex-copilot-deepseek", doc["plugins"])
            self.assertNotIn("token-plan-media@codex-copilot-deepseek", doc["plugins"])
            self.assertEqual(doc["marketplaces"]["codex-copilot-deepseek"]["source"], str(marketplace))

    def test_failed_restart_restores_all_files_and_restarts_old_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg, cat, state = (root / name for name in ("config.yaml", "models.json", "state.json"))
            cfg.write_text("model_list: []\n")
            cat.write_text('{"models": []}')
            originals = (cfg.read_text(), cat.read_text())
            error = subprocess.CalledProcessError(1, ["systemctl"])
            with patch.multiple(bridge, CONFIG_FILE=cfg, CATALOG_FILE=cat, STATE_FILE=state, IS_MACOS=False), \
                 patch.object(bridge, "fetch_models", return_value=[model()]), \
                 patch.object(bridge, "discover_provider_models", return_value={"deepseek": None, "token_plan": None}), \
                 patch.object(bridge, "client_busy", return_value=False), \
                 patch.object(bridge.subprocess, "run", return_value=Mock(returncode=1)), \
                 patch.object(bridge, "systemctl", side_effect=[error, None]) as ctl:
                with self.assertRaises(subprocess.CalledProcessError):
                    bridge.sync_locked()
            self.assertEqual((cfg.read_text(), cat.read_text()), originals)
            self.assertFalse(state.exists())
            self.assertEqual(ctl.call_count, 2)

    def test_macos_restart_uses_launchctl_and_rolls_back(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg, cat, state = (root / name for name in ("config.yaml", "models.json", "state.json"))
            cfg.write_text("model_list: []\n")
            cat.write_text('{"models": []}')
            originals = (cfg.read_text(), cat.read_text())
            replies = [Mock(returncode=0), Mock(returncode=1, stderr="boom"), Mock(returncode=0)]
            with patch.multiple(bridge, CONFIG_FILE=cfg, CATALOG_FILE=cat, STATE_FILE=state, IS_MACOS=True), \
                 patch.object(bridge, "fetch_models", return_value=[model()]), \
                 patch.object(bridge, "discover_provider_models", return_value={"deepseek": None, "token_plan": None}), \
                 patch.object(bridge, "client_busy", return_value=False), \
                 patch.object(bridge, "launchctl", side_effect=replies) as ctl, \
                 patch.object(bridge, "wait_ready") as ready:
                with self.assertRaises(subprocess.CalledProcessError):
                    bridge.sync_locked()
            self.assertEqual((cfg.read_text(), cat.read_text()), originals)
            self.assertFalse(state.exists())
            self.assertEqual(ctl.call_count, 3)
            self.assertEqual(ctl.call_args_list[0].args[0], "print")
            self.assertEqual(ctl.call_args_list[1].args[0], "kickstart")
            self.assertEqual(ctl.call_args_list[2].args[0], "kickstart")
            ready.assert_called_once()

    def test_sync_installs_tool_call_repair_hook(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg, cat, state = (root / name for name in ("config.yaml", "models.json", "state.json"))
            cfg.write_text(bridge.yaml.safe_dump({
                "model_list": [],
                "litellm_settings": {"callbacks": ["existing.callback"]},
            }))
            cat.write_text(json.dumps({"models": []}))
            with patch.multiple(bridge, CONFIG_FILE=cfg, CATALOG_FILE=cat, STATE_FILE=state, IS_MACOS=False), \
                 patch.object(bridge, "fetch_models", return_value=[model()]), \
                 patch.object(bridge, "discover_provider_models", return_value={"deepseek": None, "token_plan": None}), \
                 patch.object(bridge, "client_busy", return_value=False), \
                 patch.object(bridge.subprocess, "run", return_value=Mock(returncode=1)), \
                 patch.object(bridge, "systemctl"):
                bridge.sync_locked()
            config = bridge.yaml.safe_load(cfg.read_text())
            self.assertEqual(
                config["litellm_settings"]["callbacks"],
                [
                    "existing.callback",
                    bridge.TOOL_CALL_REPAIR_CALLBACK,
                    bridge.SPEED_MONITOR_CALLBACK,
                ],
            )
            route_names = [route["model_name"] for route in config["model_list"]]
            self.assertIn("token-plan-auto", route_names)
            catalog = json.loads(cat.read_text())
            self.assertIn("token-plan-auto", [entry["slug"] for entry in catalog["models"]])
            hook = root / bridge.TOOL_CALL_REPAIR_MODULE
            self.assertTrue(hook.exists())
            self.assertEqual(hook.read_text(), bridge.tool_call_repair_source().read_text())
            monitor = root / bridge.SPEED_MONITOR_MODULE
            self.assertTrue(monitor.exists())
            self.assertEqual(monitor.read_text(), bridge.speed_monitor_source().read_text())

    def test_sync_updates_discovered_provider_models(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg, cat, state = (root / name for name in ("config.yaml", "models.json", "state.json"))
            cfg.write_text(bridge.yaml.safe_dump({
                "model_list": [
                    {
                        "model_name": "deepseek-flash",
                        "litellm_params": {"model": "openai/deepseek-flash", "api_base": bridge.DEEPSEEK_BASE_URL},
                    },
                    {"model_name": "token-plan-auto", "litellm_params": {"model": "openai/auto", "api_base": bridge.TOKEN_PLAN_BASE_URL}},
                ]
            }))
            cat.write_text(json.dumps({"models": [{"slug": "deepseek-flash"}, {"slug": "token-plan-auto"}]}))
            with patch.multiple(bridge, CONFIG_FILE=cfg, CATALOG_FILE=cat, STATE_FILE=state, IS_MACOS=False), \
                 patch.object(bridge, "fetch_models", return_value=[model()]), \
                 patch.object(
                     bridge,
                     "discover_provider_models",
                     return_value={"deepseek": ["deepseek-next"], "token_plan": ["glm-6"]},
                 ), \
                 patch.object(bridge, "client_busy", return_value=False), \
                 patch.object(bridge.subprocess, "run", return_value=Mock(returncode=1)), \
                 patch.object(bridge, "systemctl"):
                bridge.sync_locked()
            config = bridge.yaml.safe_load(cfg.read_text())
            route_names = {route["model_name"] for route in config["model_list"]}
            self.assertIn("deepseek-next", route_names)
            self.assertIn("token-plan-glm-6", route_names)
            entries = {entry["slug"]: entry for entry in json.loads(cat.read_text())["models"]}
            self.assertEqual(entries["deepseek-next"]["visibility"], "list")
            self.assertEqual(entries["deepseek-flash"]["visibility"], "hide")
            self.assertEqual(entries["token-plan-glm-6"]["visibility"], "list")
            self.assertEqual(entries["token-plan-auto"]["visibility"], "hide")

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
            with patch.multiple(bridge, CONFIG_FILE=cfg, CATALOG_FILE=cat, STATE_FILE=state, IS_MACOS=False), \
                 patch.object(bridge, "fetch_models", return_value=[model()]), \
                 patch.object(bridge, "discover_provider_models", return_value={"deepseek": None, "token_plan": None}), \
                 patch.object(bridge, "client_busy", side_effect=[False, True]), \
                 patch.object(bridge.subprocess, "run", return_value=Mock(returncode=1)), \
                 patch.object(bridge, "systemctl") as ctl:
                with self.assertRaises(RuntimeError):
                    bridge.sync_locked()
            ctl.assert_not_called()
            self.assertFalse(state.exists())


class ServiceControlTests(unittest.TestCase):
    def test_macos_start_bootstraps_unloaded_agent(self):
        with tempfile.TemporaryDirectory() as directory:
            plist = Path(directory) / "gateway.plist"
            plist.write_text("")
            replies = [Mock(returncode=1), Mock(returncode=0, stderr="")]
            with patch.multiple(bridge, IS_MACOS=True, LAUNCH_GATEWAY=plist), \
                 patch.object(bridge, "launchctl", side_effect=replies) as ctl:
                bridge.start_gateway()
            self.assertEqual(ctl.call_args_list[0].args, ("print", f"gui/{os.getuid()}/{bridge.GATEWAY_LABEL}"))
            self.assertEqual(
                ctl.call_args_list[1].args,
                ("bootstrap", f"gui/{os.getuid()}", str(plist)),
            )

    def test_macos_stop_boots_out_loaded_agent(self):
        replies = [Mock(returncode=0), Mock(returncode=0, stderr="")]
        with patch.object(bridge, "IS_MACOS", True), \
             patch.object(bridge, "launchctl", side_effect=replies) as ctl:
            bridge.stop_gateway()
        self.assertEqual(ctl.call_args_list[1].args, ("bootout", f"gui/{os.getuid()}/{bridge.GATEWAY_LABEL}"))

    def test_macos_restart_kickstarts_loaded_agent(self):
        replies = [Mock(returncode=0), Mock(returncode=0, stderr="")]
        with patch.object(bridge, "IS_MACOS", True), \
             patch.object(bridge, "launchctl", side_effect=replies) as ctl:
            bridge.restart_gateway_service()
        self.assertEqual(
            ctl.call_args_list[1].args,
            ("kickstart", "-k", f"gui/{os.getuid()}/{bridge.GATEWAY_LABEL}"),
        )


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
            token_plan = config / "token-plan.env"
            token_plan.write_text(
                "API_GPT_TOKEN_PLAN=sk-sp-test-key\n"
                "ALIBABA_CLOUD_ACCESS_KEY_ID=test-ak\n"
                "ALIBABA_CLOUD_ACCESS_KEY_SECRET=test-secret\n"
            )
            paths = {
                "HOME": root, "CODEX": codex, "CONFIG": config, "CONFIG_FILE": config / "config.yaml",
                "CATALOG_FILE": catalog, "TOKEN_FILE": token, "ENV_FILE": env,
                "DEEPSEEK_ENV": deepseek, "TOKEN_PLAN_ENV": token_plan,
                "SERVICE_FILE": units / "copilot-chatgpt.service",
                "SYNC_SERVICE": units / "copilot-chatgpt-sync.service",
                "TIMER_FILE": units / "copilot-chatgpt-sync.timer",
                "USAGE_SERVICE": units / "copilot-chatgpt-usage.service",
            }
            with patch.multiple(bridge, IS_MACOS=False, **paths), \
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
            self.assertTrue(doc["features"]["respect_system_proxy"])
            self.assertTrue(doc["features"]["enable_mcp_apps"])
            self.assertTrue(doc["suppress_unstable_features_warning"])
            self.assertEqual(doc["marketplaces"]["codex-copilot-deepseek"]["source"], str(config / "codex-plugin"))
            self.assertTrue(doc["plugins"]["codex-bridge@codex-copilot-deepseek"]["enabled"])
            self.assertNotIn("copilot-usage@codex-copilot-deepseek", doc["plugins"])
            self.assertNotIn("token-plan-media@codex-copilot-deepseek", doc["plugins"])
            self.assertNotIn("copilot_usage", doc.get("mcp_servers", {}))
            plugin_mcp = json.loads((config / "codex-plugin/plugins/codex-bridge/.mcp.json").read_text())
            server = plugin_mcp["mcpServers"]["codex_bridge"]
            self.assertIn("codex_bridge_plugin.py", " ".join(server["args"]))
            self.assertEqual(server["tool_timeout_sec"], 600)
            self.assertTrue((codex / "plugins/cache/codex-copilot-deepseek/codex-bridge/1.1.0/.codex-plugin/plugin.json").exists())
            self.assertTrue((codex / "plugins/cache/codex-copilot-deepseek/codex-bridge/1.1.0/skills/codex-bridge/SKILL.md").exists())
            self.assertFalse((codex / "plugins/cache/codex-copilot-deepseek/copilot-usage").exists())
            self.assertFalse((codex / "plugins/cache/codex-copilot-deepseek/token-plan-media").exists())
            self.assertEqual(doc["tui"]["status_line_provider"]["server"], "codex_bridge")
            self.assertEqual(doc["tui"]["status_line_provider"]["tool"], "usage_status")
            self.assertEqual(deepseek.read_text(), "API_GPT_DEEPSEEK=test-key\n")
            self.assertIn("API_GPT_TOKEN_PLAN=sk-sp-test-key\n", token_plan.read_text())
            self.assertIn("ALIBABA_CLOUD_ACCESS_KEY_ID=test-ak\n", token_plan.read_text())
            self.assertIn("ALIBABA_CLOUD_ACCESS_KEY_SECRET=test-secret\n", token_plan.read_text())
            gateway = bridge.yaml.safe_load(paths["CONFIG_FILE"].read_text())
            self.assertIn(bridge.TOOL_CALL_REPAIR_CALLBACK, gateway["litellm_settings"]["callbacks"])
            token_plan_routes = [
                route for route in gateway["model_list"]
                if route["model_name"].startswith(bridge.TOKEN_PLAN_MODEL_PREFIX)
            ]
            self.assertEqual(len(token_plan_routes), len(bridge.TOKEN_PLAN_MODELS))
            self.assertTrue((config / bridge.TOOL_CALL_REPAIR_MODULE).exists())
            self.assertIn("EnvironmentFile=%h/.config/copilot-chatgpt/service.env", paths["SERVICE_FILE"].read_text())
            self.assertIn("EnvironmentFile=-%h/.config/copilot-chatgpt/token-plan.env", paths["SERVICE_FILE"].read_text())
            self.assertIn("gateway_launcher.py", paths["SERVICE_FILE"].read_text())
            self.assertIn("usage_server.py", paths["USAGE_SERVICE"].read_text())
            self.assertTrue((codex / "backup-copilot-chatgpt/config-before-bridge.toml").exists())

    def test_setup_creates_optional_token_plan_env_when_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            codex = root / ".codex"
            config = root / ".config/copilot-chatgpt"
            units = root / ".config/systemd/user"
            codex.mkdir(parents=True)
            (config / "github-token").mkdir(parents=True)
            (codex / "config.toml").write_text('model = "deepseek-flash"\n')
            catalog = codex / "models.json"
            catalog.write_text(json.dumps({"models": []}))
            token = config / "github-token/access-token"
            token.write_text("test-token")
            env = config / "service.env"
            env.write_text("LITELLM_MASTER_KEY=test-key\n")
            deepseek = config / "deepseek.env"
            deepseek.write_text("API_GPT_DEEPSEEK=test-key\n")
            token_plan = config / "token-plan.env"
            paths = {
                "HOME": root, "CODEX": codex, "CONFIG": config, "CONFIG_FILE": config / "config.yaml",
                "CATALOG_FILE": catalog, "TOKEN_FILE": token, "ENV_FILE": env,
                "DEEPSEEK_ENV": deepseek, "TOKEN_PLAN_ENV": token_plan,
                "SERVICE_FILE": units / "copilot-chatgpt.service",
                "SYNC_SERVICE": units / "copilot-chatgpt-sync.service",
                "TIMER_FILE": units / "copilot-chatgpt-sync.timer",
                "USAGE_SERVICE": units / "copilot-chatgpt-usage.service",
            }
            with patch.multiple(bridge, IS_MACOS=False, **paths), \
                 patch.object(bridge, "client_busy", return_value=False), \
                 patch.object(bridge, "fetch_models", return_value=[model()]), \
                 patch.object(bridge, "sync", return_value=True), \
                 patch.object(bridge, "systemctl"), \
                 patch.object(bridge, "wait_ready"), \
                 patch.object(bridge.sys.stdin, "isatty", return_value=False), \
                 patch.object(bridge.subprocess, "run", return_value=Mock(returncode=0, stderr="")):
                bridge.setup()
            self.assertEqual(token_plan.read_text(), "API_GPT_TOKEN_PLAN=\n")
            self.assertEqual(token_plan.stat().st_mode & 0o777, 0o600)

    def test_setup_prompts_when_existing_deepseek_key_is_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            codex = root / ".codex"
            config = root / ".config/copilot-chatgpt"
            units = root / ".config/systemd/user"
            codex.mkdir(parents=True)
            (config / "github-token").mkdir(parents=True)
            (codex / "config.toml").write_text('model = "deepseek-flash"\n')
            catalog = codex / "models.json"
            catalog.write_text(json.dumps({"models": [{"slug": "deepseek-flash"}, {"slug": "deepseek-v4-pro"}]}))
            token = config / "github-token/access-token"
            token.write_text("test-token")
            env = config / "service.env"
            env.write_text("LITELLM_MASTER_KEY=test-key\n")
            deepseek = config / "deepseek.env"
            deepseek.write_text("API_GPT_DEEPSEEK=\n")
            token_plan = config / "token-plan.env"
            token_plan.write_text("API_GPT_TOKEN_PLAN=sk-sp-test-key\n")
            paths = {
                "HOME": root, "CODEX": codex, "CONFIG": config, "CONFIG_FILE": config / "config.yaml",
                "CATALOG_FILE": catalog, "TOKEN_FILE": token, "ENV_FILE": env,
                "DEEPSEEK_ENV": deepseek, "TOKEN_PLAN_ENV": token_plan,
                "SERVICE_FILE": units / "copilot-chatgpt.service",
                "SYNC_SERVICE": units / "copilot-chatgpt-sync.service",
                "TIMER_FILE": units / "copilot-chatgpt-sync.timer",
                "USAGE_SERVICE": units / "copilot-chatgpt-usage.service",
            }
            with patch.multiple(bridge, IS_MACOS=False, **paths), \
                 patch.object(bridge, "client_busy", return_value=False), \
                 patch.object(bridge, "fetch_models", return_value=[model()]), \
                 patch.object(bridge, "sync", return_value=True), \
                 patch.object(bridge, "systemctl"), \
                 patch.object(bridge, "wait_ready"), \
                 patch.object(bridge.getpass, "getpass", return_value="sk-new-key"), \
                 patch.object(bridge.subprocess, "run", return_value=Mock(returncode=0, stderr="")):
                bridge.setup()
            self.assertEqual(deepseek.read_text(), "API_GPT_DEEPSEEK=sk-new-key\n")

    def test_setup_bootstraps_missing_codex_config_and_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            codex = root / ".codex"
            config = root / ".config/copilot-chatgpt"
            units = root / ".config/systemd/user"
            (config / "github-token").mkdir(parents=True)
            token = config / "github-token/access-token"
            token.write_text("test-token")
            env = config / "service.env"
            env.write_text("LITELLM_MASTER_KEY=test-key\n")
            deepseek = config / "deepseek.env"
            deepseek.write_text("API_GPT_DEEPSEEK=test-key\n")
            token_plan = config / "token-plan.env"
            token_plan.write_text("API_GPT_TOKEN_PLAN=sk-sp-test-key\n")
            catalog = codex / "models.json"
            paths = {
                "HOME": root, "CODEX": codex, "CONFIG": config, "CONFIG_FILE": config / "config.yaml",
                "CATALOG_FILE": catalog, "TOKEN_FILE": token, "ENV_FILE": env,
                "DEEPSEEK_ENV": deepseek, "TOKEN_PLAN_ENV": token_plan,
                "SERVICE_FILE": units / "copilot-chatgpt.service",
                "SYNC_SERVICE": units / "copilot-chatgpt-sync.service",
                "TIMER_FILE": units / "copilot-chatgpt-sync.timer",
                "USAGE_SERVICE": units / "copilot-chatgpt-usage.service",
            }
            with patch.multiple(bridge, IS_MACOS=False, **paths), \
                 patch.object(bridge, "client_busy", return_value=False), \
                 patch.object(bridge, "fetch_models", return_value=[model()]), \
                 patch.object(bridge, "sync", return_value=True), \
                 patch.object(bridge, "systemctl"), \
                 patch.object(bridge, "wait_ready"), \
                 patch.object(bridge.subprocess, "run", return_value=Mock(returncode=0, stderr="")):
                bridge.setup()
            doc = bridge.tomlkit.parse((codex / "config.toml").read_text())
            self.assertEqual(doc["model_provider"], "local_router")
            self.assertEqual(doc["model"], "deepseek-flash")
            self.assertEqual(doc["model_catalog_json"], str(catalog))
            entries = {item["slug"]: item for item in json.loads(catalog.read_text())["models"]}
            token_plan_slugs = {
                bridge.TOKEN_PLAN_MODEL_PREFIX + slug for slug in bridge.TOKEN_PLAN_MODELS
            }
            self.assertEqual(set(entries), {"deepseek-flash", "deepseek-v4-pro"} | token_plan_slugs)
            self.assertEqual(entries["deepseek-flash"]["context_window"], 1048576)
            self.assertEqual(entries["deepseek-flash"]["default_reasoning_level"], "high")
            self.assertEqual(entries["deepseek-flash"]["shell_type"], "shell_command")
            self.assertEqual(entries["deepseek-v4-pro"]["input_modalities"], ["text"])
            self.assertIn("token-plan-qwen3.8-max", entries)

    def test_ensure_codex_catalog_adds_only_missing_deepseek_models(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = Path(directory) / "models.json"
            catalog.write_text(json.dumps({
                "models": [
                    {"slug": "custom", "display_name": "Custom"},
                    {"slug": "deepseek-flash", "display_name": "Keep Me"},
                ]
            }))
            with patch.object(bridge, "CATALOG_FILE", catalog):
                bridge.ensure_codex_catalog()
            entries = {item["slug"]: item for item in json.loads(catalog.read_text())["models"]}
            self.assertEqual(entries["custom"], {"slug": "custom", "display_name": "Custom"})
            self.assertEqual(entries["deepseek-flash"], {"slug": "deepseek-flash", "display_name": "Keep Me"})
            self.assertIn("deepseek-v4-pro", entries)
            self.assertEqual(entries["deepseek-v4-pro"]["display_name"], "DeepSeek-V4-Pro")
            self.assertEqual(entries["token-plan-qwen3.8-max"]["display_name"], "Token Plan qwen3.8-max")

    def test_ensure_codex_catalog_rejects_invalid_json(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = Path(directory) / "models.json"
            catalog.write_text("{not json")
            with patch.object(bridge, "CATALOG_FILE", catalog):
                with self.assertRaises(RuntimeError):
                    bridge.ensure_codex_catalog()
            self.assertEqual(catalog.read_text(), "{not json")

    def test_macos_setup_writes_launch_agents_and_bootstraps(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            codex = root / ".codex"
            config = root / ".config/copilot-chatgpt"
            agents = root / "Library/LaunchAgents"
            logs = root / "Library/Logs/copilot-chatgpt"
            codex.mkdir(parents=True)
            (config / "github-token").mkdir(parents=True)
            (codex / "config.toml").write_text('model = "deepseek-flash"\n')
            catalog = codex / "models.json"
            catalog.write_text(json.dumps({"models": [{"slug": "deepseek-flash"}, {"slug": "deepseek-v4-pro"}]}))
            token = config / "github-token/access-token"
            token.write_text("test-token")
            env = config / "service.env"
            env.write_text("LITELLM_MASTER_KEY=test-key\n")
            deepseek = config / "deepseek.env"
            deepseek.write_text("API_GPT_DEEPSEEK=test-key\n")
            token_plan = config / "token-plan.env"
            token_plan.write_text("API_GPT_TOKEN_PLAN=sk-sp-test-key\n")
            gateway_plist = agents / f"{bridge.GATEWAY_LABEL}.plist"
            sync_plist = agents / f"{bridge.SYNC_LABEL}.plist"
            usage_plist = agents / f"{bridge.USAGE_LABEL}.plist"
            paths = {
                "HOME": root, "CODEX": codex, "CONFIG": config, "CONFIG_FILE": config / "config.yaml",
                "CATALOG_FILE": catalog, "TOKEN_FILE": token, "ENV_FILE": env,
                "DEEPSEEK_ENV": deepseek, "TOKEN_PLAN_ENV": token_plan,
                "LAUNCH_GATEWAY": gateway_plist,
                "LAUNCH_SYNC": sync_plist, "LAUNCH_USAGE": usage_plist, "LOG_DIR": logs,
            }
            with patch.multiple(bridge, IS_MACOS=True, **paths), \
                 patch.object(bridge, "client_busy", return_value=False), \
                 patch.object(bridge, "fetch_models", return_value=[model()]), \
                 patch.object(bridge, "sync", return_value=True), \
                 patch.object(bridge, "launchctl", return_value=Mock(returncode=0, stderr="")) as ctl, \
                 patch.object(bridge, "systemctl") as systemctl, \
                 patch.object(bridge, "wait_ready"), \
                 patch.object(bridge.subprocess, "run", return_value=Mock(returncode=0, stderr="", stdout="OK")):
                bridge.setup()
            gateway = plistlib.loads(gateway_plist.read_bytes())
            sync = plistlib.loads(sync_plist.read_bytes())
            usage_agent = plistlib.loads(usage_plist.read_bytes())
            self.assertEqual(gateway["Label"], bridge.GATEWAY_LABEL)
            self.assertTrue(gateway["RunAtLoad"])
            self.assertEqual(gateway["KeepAlive"], {"SuccessfulExit": False})
            command = gateway["ProgramArguments"][2]
            self.assertIn(str(env), command)
            self.assertIn(str(deepseek), command)
            self.assertIn(str(token_plan), command)
            self.assertIn("gateway_launcher.py", command)
            self.assertIn("--port 41437", command)
            self.assertEqual(sync["Label"], bridge.SYNC_LABEL)
            self.assertEqual(sync["StartInterval"], 300)
            self.assertEqual(sync["ProgramArguments"][-1], "sync")
            self.assertEqual(usage_agent["Label"], bridge.USAGE_LABEL)
            self.assertIn("usage_server.py", " ".join(usage_agent["ProgramArguments"]))
            self.assertIn("--port", usage_agent["ProgramArguments"])
            self.assertIn("41438", usage_agent["ProgramArguments"])
            self.assertTrue(gateway["StandardOutPath"].startswith(str(logs)))
            self.assertEqual(ctl.call_args_list[0].args, ("bootout", f"gui/{os.getuid()}/{bridge.GATEWAY_LABEL}"))
            self.assertEqual(ctl.call_args_list[1].args[:2], ("bootstrap", f"gui/{os.getuid()}"))
            self.assertEqual(ctl.call_args_list[2].args, ("bootout", f"gui/{os.getuid()}/{bridge.SYNC_LABEL}"))
            self.assertEqual(ctl.call_args_list[3].args[:2], ("bootstrap", f"gui/{os.getuid()}"))
            self.assertEqual(ctl.call_args_list[4].args, ("bootout", f"gui/{os.getuid()}/{bridge.USAGE_LABEL}"))
            self.assertEqual(ctl.call_args_list[5].args[:2], ("bootstrap", f"gui/{os.getuid()}"))
            systemctl.assert_not_called()
            doc = bridge.tomlkit.parse((codex / "config.toml").read_text())
            self.assertEqual(doc["model_provider"], "local_router")
            self.assertTrue((codex / "backup-copilot-chatgpt/config-before-bridge.toml").exists())


class CodexShellProxyTests(unittest.TestCase):
    def test_writes_updates_and_removes_managed_shell_proxy(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory)
            doc = bridge.tomlkit.parse(
                '[shell_environment_policy]\ninherit = "core"\n'
                '[shell_environment_policy.set]\nMY_VAR = "1"\n'
            )
            first = {
                "http_proxy": "http://127.0.0.1:7897",
                "https_proxy": "http://127.0.0.1:7897",
                "no_proxy": "127.0.0.1,localhost",
            }
            with patch.object(bridge, "CONFIG", config):
                managed = bridge.sync_codex_shell_proxy(doc, first)
                self.assertEqual(managed, {**first, bridge.SHELL_PROXY_MARKER: "1"})
                policy = doc["shell_environment_policy"]
                self.assertEqual(policy["inherit"], "core")
                self.assertEqual(policy["set"]["MY_VAR"], "1")
                self.assertEqual(policy["set"]["http_proxy"], "http://127.0.0.1:7897")
                self.assertEqual(policy["set"][bridge.SHELL_PROXY_MARKER], "1")
                self.assertTrue((config / "codex-proxy-env.json").exists())

                updated = {"http_proxy": "http://127.0.0.1:7899", "no_proxy": "127.0.0.1,localhost"}
                bridge.sync_codex_shell_proxy(doc, updated)
                policy = doc["shell_environment_policy"]
                self.assertEqual(policy["set"]["http_proxy"], "http://127.0.0.1:7899")
                self.assertNotIn("https_proxy", policy["set"])

                bridge.sync_codex_shell_proxy(doc, {})
                policy = doc["shell_environment_policy"]
                self.assertEqual(dict(policy["set"]), {"MY_VAR": "1"})
                self.assertEqual(policy["inherit"], "core")
                self.assertFalse((config / "codex-proxy-env.json").exists())

    def test_preserves_user_proxy_override_and_removes_empty_tables(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory)
            doc = bridge.tomlkit.parse('[shell_environment_policy.set]\nhttps_proxy = "http://custom:8080"\n')
            detected = {
                "http_proxy": "http://127.0.0.1:7897",
                "https_proxy": "http://127.0.0.1:7897",
            }
            with patch.object(bridge, "CONFIG", config):
                managed = bridge.sync_codex_shell_proxy(doc, detected)
                self.assertEqual(
                    managed,
                    {"http_proxy": "http://127.0.0.1:7897", bridge.SHELL_PROXY_MARKER: "1"},
                )
                self.assertEqual(doc["shell_environment_policy"]["set"]["https_proxy"], "http://custom:8080")
                bridge.sync_codex_shell_proxy(doc, {})
                self.assertEqual(doc["shell_environment_policy"]["set"]["https_proxy"], "http://custom:8080")
                self.assertNotIn("http_proxy", doc["shell_environment_policy"]["set"])

            empty = bridge.tomlkit.parse('model = "deepseek-flash"\n')
            with patch.object(bridge, "CONFIG", config):
                self.assertEqual(bridge.sync_codex_shell_proxy(empty, {}), {})
            self.assertNotIn("shell_environment_policy", empty)


class ShellHookTests(unittest.TestCase):
    def test_installs_idempotent_zsh_hook_and_preserves_existing_content(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / "home"
            config = root / "config"
            home.mkdir()
            zshenv = home / ".zshenv"
            zshenv.write_text("export EXISTING=1\n")
            with patch.multiple(bridge, HOME=home, CONFIG=config, IS_MACOS=True):
                updated = bridge.install_shell_proxy_hook()
                first = zshenv.read_text()
                bridge.install_shell_proxy_hook()
                second = zshenv.read_text()
            self.assertEqual(updated, [zshenv])
            self.assertEqual(first, second)
            self.assertTrue(first.startswith("export EXISTING=1\n"))
            self.assertEqual(first.count(bridge.SHELL_HOOK_START), 1)
            self.assertEqual(first.count(bridge.SHELL_HOOK_END), 1)
            self.assertIn(str(config / "shell-proxy.sh"), first)
            script = (config / "shell-proxy.sh").read_text()
            self.assertIn("system_proxy.py", script)
            self.assertIn("--shell", script)
            self.assertIn(bridge.SHELL_PROXY_MARKER, script)
            self.assertTrue((config / "backups/.zshenv.before-bridge").exists())

    def test_gateway_service_env_block_is_updated_and_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / "service.env"
            env_file.write_text("LITELLM_MASTER_KEY=test-key\n")
            first = {
                "http_proxy": "http://127.0.0.1:7897",
                "https_proxy": "http://127.0.0.1:7897",
                "no_proxy": "127.0.0.1,localhost",
            }
            second = {"http_proxy": "http://127.0.0.1:7899", "no_proxy": "127.0.0.1,localhost"}
            with patch.object(bridge, "ENV_FILE", env_file):
                with patch.object(bridge.system_proxy, "detect_proxy", return_value=first):
                    bridge.sync_gateway_service_proxy()
                content = env_file.read_text()
                self.assertIn("LITELLM_MASTER_KEY=test-key", content)
                self.assertIn(bridge.GATEWAY_PROXY_START, content)
                self.assertIn(f"{bridge.system_proxy.MANAGED_SERVICE_MARKER}=1", content)
                self.assertIn("http_proxy=http://127.0.0.1:7897", content)
                self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)

                with patch.object(bridge.system_proxy, "detect_proxy", return_value=second):
                    bridge.sync_gateway_service_proxy()
                content = env_file.read_text()
                self.assertEqual(content.count(bridge.GATEWAY_PROXY_START), 1)
                self.assertIn("http_proxy=http://127.0.0.1:7899", content)
                self.assertNotIn("https_proxy=", content)

                with patch.object(bridge.system_proxy, "detect_proxy", return_value={}):
                    bridge.sync_gateway_service_proxy()
                self.assertEqual(env_file.read_text(), "LITELLM_MASTER_KEY=test-key\n")


if __name__ == "__main__":
    unittest.main()
