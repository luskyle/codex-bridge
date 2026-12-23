import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gateway_launcher
import system_proxy


SCUTIL_SAMPLE = """<dictionary> {
  ExceptionsList : <array> {
    0 : 127.0.0.1
    1 : 192.168.0.0/16
    2 : localhost
    3 : *.local
    4 : *.crashlytics.com
    5 : <local>
  }
  FTPPassive : 1
  HTTPEnable : 1
  HTTPPort : 7897
  HTTPProxy : 127.0.0.1
  HTTPSEnable : 1
  HTTPSPort : 7897
  HTTPSProxy : 127.0.0.1
  ProxyAutoConfigEnable : 0
  SOCKSEnable : 1
  SOCKSPort : 7897
  SOCKSProxy : 127.0.0.1
}
"""


class DetectionTests(unittest.TestCase):
    def test_parses_macos_clash_system_proxy_and_exceptions(self):
        settings = system_proxy.parse_macos_proxy(SCUTIL_SAMPLE)
        self.assertEqual(settings["http_proxy"], "http://127.0.0.1:7897")
        self.assertEqual(settings["https_proxy"], "http://127.0.0.1:7897")
        self.assertNotIn("all_proxy", settings)
        self.assertEqual(
            settings["no_proxy"],
            "127.0.0.1,localhost,::1,192.168.0.0/16,.local,.crashlytics.com",
        )

    def test_socks_only_system_proxy_uses_all_proxy(self):
        text = """<dictionary> {
  HTTPEnable : 0
  HTTPSEnable : 0
  SOCKSEnable : 1
  SOCKSPort : 7897
  SOCKSProxy : 127.0.0.1
}
"""
        settings = system_proxy.parse_macos_proxy(text)
        self.assertEqual(settings["all_proxy"], "socks5h://127.0.0.1:7897")
        self.assertNotIn("http_proxy", settings)
        self.assertIn("127.0.0.1", settings["no_proxy"])

    def test_disabled_proxy_returns_empty_mapping(self):
        text = "<dictionary> {\n  HTTPEnable : 0\n  HTTPSEnable : 0\n  SOCKSEnable : 0\n}\n"
        self.assertEqual(system_proxy.parse_macos_proxy(text), {})

    def test_explicit_environment_is_preferred_and_normalized(self):
        env = {"HTTP_PROXY": "127.0.0.1:8888", "NO_PROXY": "internal.test, *.corp.example"}
        with patch.object(system_proxy, "detect_macos_proxy") as detect:
            settings = system_proxy.detect_proxy(env, platform="darwin")
        detect.assert_not_called()
        self.assertEqual(settings["http_proxy"], "http://127.0.0.1:8888")
        self.assertEqual(settings["https_proxy"], "http://127.0.0.1:8888")
        self.assertEqual(settings["no_proxy"], "127.0.0.1,localhost,::1,internal.test,.corp.example")

    def test_falls_back_to_os_proxy_when_environment_has_none(self):
        with patch.object(system_proxy, "detect_macos_proxy", return_value={
            "http_proxy": "http://127.0.0.1:7897", "https_proxy": "http://127.0.0.1:7897",
        }) as detect:
            settings = system_proxy.detect_proxy({}, platform="darwin")
        detect.assert_called_once()
        self.assertEqual(settings["https_proxy"], "http://127.0.0.1:7897")
        self.assertIn("localhost", settings["no_proxy"])

    def test_linux_gnome_manual_proxy_is_detected(self):
        values = {
            ("org.gnome.system.proxy", "mode"): "'manual'",
            ("org.gnome.system.proxy.http", "host"): "'127.0.0.1'",
            ("org.gnome.system.proxy.http", "port"): "7897",
            ("org.gnome.system.proxy.https", "host"): "''",
            ("org.gnome.system.proxy.https", "port"): "0",
            ("org.gnome.system.proxy.http", "enabled"): "true",
            ("org.gnome.system.proxy", "ignore-hosts"): "['localhost', '127.0.0.0/8', '*.internal']",
        }
        with patch.object(system_proxy, "_gsettings_get", side_effect=lambda schema, key: values.get((schema, key), "")):
            settings = system_proxy.detect_proxy({}, platform="linux")
        self.assertEqual(settings["http_proxy"], "http://127.0.0.1:7897")
        self.assertEqual(settings["https_proxy"], "http://127.0.0.1:7897")
        self.assertEqual(settings["no_proxy"], "127.0.0.1,localhost,::1,127.0.0.0/8,.internal")


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        system_proxy._reset_runtime_state()

    def tearDown(self):
        system_proxy._reset_runtime_state()

    def test_apply_refreshes_detected_values_and_removes_stale_ones(self):
        first = {"http_proxy": "http://127.0.0.1:7897", "https_proxy": "http://127.0.0.1:7897", "no_proxy": "localhost"}
        second = {"http_proxy": "http://127.0.0.1:7898", "no_proxy": "localhost"}
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(system_proxy, "detect_proxy", side_effect=[first, second, {}]):
                system_proxy.apply_to_environ()
                self.assertEqual(os.environ["http_proxy"], "http://127.0.0.1:7897")
                self.assertEqual(os.environ["https_proxy"], "http://127.0.0.1:7897")
                system_proxy.apply_to_environ()
                self.assertEqual(os.environ["http_proxy"], "http://127.0.0.1:7898")
                self.assertNotIn("https_proxy", os.environ)
                system_proxy.apply_to_environ()
                self.assertNotIn("http_proxy", os.environ)
                self.assertNotIn("no_proxy", os.environ)

    def test_explicit_process_environment_is_not_overwritten(self):
        with patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:8888"}, clear=True):
            with patch.object(system_proxy, "detect_macos_proxy", return_value={"https_proxy": "http://127.0.0.1:7897"}) as detect:
                settings = system_proxy.detect_proxy(os.environ, platform="darwin")
            detect.assert_not_called()
            self.assertEqual(settings["http_proxy"], "http://127.0.0.1:8888")
            self.assertEqual(settings["https_proxy"], "http://127.0.0.1:8888")

    def test_enriched_environ_returns_copy_with_detected_proxy(self):
        base = {"PATH": "/usr/bin"}
        with patch.object(system_proxy, "detect_macos_proxy", return_value={
            "http_proxy": "http://127.0.0.1:7897", "https_proxy": "http://127.0.0.1:7897",
        }):
            with patch.object(system_proxy.sys, "platform", "darwin"):
                result = system_proxy.enriched_environ(base)
        self.assertEqual(result["http_proxy"], "http://127.0.0.1:7897")
        self.assertNotIn("http_proxy", base)

    def test_shell_exports_are_quoted_for_eval(self):
        output = system_proxy.shell_exports({
            "http_proxy": "http://127.0.0.1:7897",
            "no_proxy": "127.0.0.1,localhost,::1",
        })
        self.assertEqual(
            output,
            "export http_proxy=http://127.0.0.1:7897\nexport no_proxy=127.0.0.1,localhost,::1\n",
        )

    def test_clear_managed_environment_removes_only_cached_proxy_values(self):
        env = {
            system_proxy.MANAGED_SERVICE_MARKER: "1",
            "http_proxy": "http://127.0.0.1:7897",
            "HTTPS_PROXY": "http://127.0.0.1:7897",
            "no_proxy": "localhost",
            "KEEP": "1",
        }
        self.assertTrue(system_proxy.clear_managed_environment(env))
        self.assertEqual(env, {"KEEP": "1"})
        self.assertFalse(system_proxy.clear_managed_environment(env))


class GatewayLauncherTests(unittest.TestCase):
    def test_execs_litellm_after_applying_proxy(self):
        with patch.object(gateway_launcher.system_proxy, "clear_managed_environment") as clear, \
             patch.object(gateway_launcher.system_proxy, "apply_to_environ", return_value={"http_proxy": "http://127.0.0.1:7897"}) as apply, \
             patch.object(gateway_launcher.os, "execv") as execv:
            gateway_launcher.main(["--config", "config.yaml", "--port", "41437"])
        clear.assert_called_once_with()
        apply.assert_called_once_with()
        litellm = str(Path(sys.executable).absolute().parent / "litellm")
        execv.assert_called_once_with(litellm, [litellm, "--config", "config.yaml", "--port", "41437"])

    def test_loads_token_plan_env_for_existing_service_units(self):
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / "token-plan.env"
            env_file.write_text("API_GPT_TOKEN_PLAN=sk-sp-test\n")
            with patch.dict(gateway_launcher.os.environ, {}, clear=True):
                gateway_launcher.load_token_plan_env(env_file)
                self.assertEqual(gateway_launcher.os.environ["API_GPT_TOKEN_PLAN"], "sk-sp-test")
            with patch.dict(gateway_launcher.os.environ, {}, clear=True):
                gateway_launcher.load_token_plan_env(Path(directory) / "missing.env")
                self.assertEqual(gateway_launcher.os.environ["API_GPT_TOKEN_PLAN"], "")
            with patch.dict(gateway_launcher.os.environ, {"API_GPT_TOKEN_PLAN": "sk-sp-existing"}, clear=True):
                gateway_launcher.load_token_plan_env(env_file)
                self.assertEqual(gateway_launcher.os.environ["API_GPT_TOKEN_PLAN"], "sk-sp-existing")


if __name__ == "__main__":
    unittest.main()
