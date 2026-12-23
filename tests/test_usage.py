import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import usage
import usage_mcp
from usage_dashboard import build_dashboard_html


SAMPLE_SNAPSHOT = {
    "ok": True,
    "deepseek": {
        "ok": True,
        "available": True,
        "currency": "CNY",
        "total": 642.57,
        "granted": 0.0,
        "topped_up": 642.57,
    },
    "token_plan": {
        "ok": True,
        "has_quota": True,
        "used_percent": 25.0,
        "remaining_percent": 75.0,
        "reset_time": 1790920800000,
        "primary": {
            "key": "per1Month",
            "count": 1,
            "unit": "Month",
            "used_percent": 25.0,
            "remaining_percent": 75.0,
            "reset_time": 1790920800000,
        },
        "windows": [
            {
                "key": "per1Month",
                "count": 1,
                "unit": "Month",
                "used_percent": 25.0,
                "remaining_percent": 75.0,
                "reset_time": 1790920800000,
            }
        ],
    },
    "copilot": {
        "ok": True,
        "plan": "individual_max",
        "reset_date": "2027-01-01",
        "premium": {
            "unlimited": False,
            "has_quota": False,
            "entitlement": 20000.0,
            "used": 20052.0,
            "remaining": -53.0,
            "remaining_credits": 0.0,
            "percent_remaining": 0.0,
        },
    },
    "speed": {
        "latest": {
            "model": "deepseek-flash",
            "output_tokens": 221,
            "reasoning_tokens": 97,
            "duration_ms": 2514,
            "ttft_ms": 1466,
            "tokens_per_second": 87.9,
            "decode_tokens_per_second": 210.9,
            "completed_at": 1797757750,
        },
        "recent": [],
    },
}


class UsageTests(unittest.TestCase):
    def test_formats_balance_quota_and_speed(self):
        snapshot = SAMPLE_SNAPSHOT
        self.assertEqual(usage.deepseek_summary(snapshot["deepseek"]), "DeepSeek ¥642.57")
        self.assertIn("可用", usage.deepseek_detail(snapshot["deepseek"]))
        self.assertEqual(usage.token_plan_summary(snapshot["token_plan"]), "Token Plan 剩余 75%")
        self.assertIn("本月已用 25%", usage.token_plan_detail(snapshot["token_plan"]))
        self.assertIn("重置", usage.token_plan_detail(snapshot["token_plan"]))
        self.assertEqual(
            usage.copilot_summary(snapshot["copilot"]),
            "Copilot Max 剩余 0%（已用 20052/20000）",
        )
        self.assertIn("重置 2027-01-01", usage.copilot_detail(snapshot["copilot"]))
        self.assertEqual(usage.speed_value(snapshot["speed"]), "88 tok/s")
        self.assertIn("解码 211 tok/s", usage.speed_detail(snapshot["speed"]))

    def test_session_file_speed_and_usage_are_parsed(self):
        with tempfile.TemporaryDirectory() as directory:
            sessions = Path(directory) / "sessions"
            sessions.mkdir()
            path = sessions / "rollout-2026-12-20-01a292a5-b550-7f53-a2b6-f6951815d5b4.jsonl"
            events = [
                {"type": "token_usage_record", "payload": {
                    "turn_id": "turn-1", "model": "deepseek-flash",
                    "turn_token_usage": {"input_tokens": 100, "output_tokens": 50, "reasoning_output_tokens": 10, "total_tokens": 150},
                }},
                {"type": "event_msg", "payload": {
                    "type": "task_complete", "turn_id": "turn-1", "duration_ms": 2000,
                    "time_to_first_token_ms": 500, "completed_at": 1000,
                }},
                {"type": "event_msg", "payload": {
                    "type": "task_complete", "turn_id": "turn-2", "duration_ms": 1000, "error": {"message": "failed"},
                }},
            ]
            path.write_text("\n".join(json.dumps(event) for event in events) + "\n")
            with patch.object(usage, "SESSIONS", sessions):
                speed = usage.get_speed("01a292a5-b550-7f53-a2b6-f6951815d5b4")
                all_speed = usage.get_speed()
            self.assertEqual(speed["latest"]["output_tokens"], 50)
            self.assertEqual(speed["latest"]["tokens_per_second"], 25.0)
            self.assertEqual(speed["latest"]["decode_tokens_per_second"], 33.3)
            self.assertEqual(all_speed["latest"]["turn_id"], "turn-1")

    def test_cached_section_returns_stale_data_on_error(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache.json"
            with patch.object(usage, "CACHE_FILE", cache):
                first = usage._cached_section("deepseek", lambda: {"total": 1.0}, ttl=60)
                self.assertEqual(first, {"ok": True, "total": 1.0})
                cache.write_text(json.dumps({"deepseek": {"ts": 1, "ok": True, "data": first}}))
                stale = usage._cached_section("deepseek", lambda: (_ for _ in ()).throw(RuntimeError("boom")), ttl=60)
                self.assertTrue(stale["stale"])
                self.assertIn("boom", stale["error"])
                self.assertEqual(stale["total"], 1.0)

    def test_statusline_tree_and_dashboard_html(self):
        state = {
            "thread": {
                "id": "01a292a5-b550-7f53-a2b6-f6951815d5b4",
                "model": {"display_name": "DeepSeek-Flash"},
            }
        }
        with patch.object(usage_mcp.usage, "usage_snapshot", return_value=SAMPLE_SNAPSHOT):
            tree = usage_mcp.render_statusline(state)
        self.assertEqual(tree["type"], "row")
        texts = json.dumps(tree, ensure_ascii=False)
        self.assertIn("DeepSeek ¥642.57", texts)
        self.assertIn("Token Plan 剩余 75%", texts)
        self.assertIn("Copilot Max 剩余 0%", texts)
        self.assertIn("88 tok/s", texts)

        tree_resource = usage_mcp.respond("resources/read", {
            "uri": usage_mcp.STATUSLINE_URI,
            "_meta": {"com.openai/codex-statusline-state": state},
        })
        self.assertEqual(tree_resource["contents"][0]["mimeType"], "application/json")

        html = build_dashboard_html(SAMPLE_SNAPSHOT)
        self.assertIn("Codex 用量与速度", html)
        self.assertIn("DeepSeek", html)
        self.assertIn("Token Plan 余量", html)
        self.assertIn("usage.json", html)

        tool = usage_mcp.respond("tools/list", {})["tools"][0]
        self.assertEqual(tool["_meta"]["ui"]["resourceUri"], usage_mcp.DASHBOARD_URI)
        self.assertEqual(tool["_meta"]["openai/ui"]["entrypoints"][0]["type"], "statusline")

    def test_token_plan_windows_and_quota_data_are_parsed(self):
        response = {
            "data": {
                "DataV2": {
                    "data": {
                        "data": {
                            "per1WeekPercentage": 0.13,
                            "per1WeekResetTime": 1786417680000,
                            "per5HourPercentage": 0.43,
                            "per5HourResetTime": 1785868560000,
                            "requestId": "ignored",
                        }
                    }
                }
            }
        }
        windows = usage._token_plan_windows(response)
        self.assertEqual([window["key"] for window in windows], ["per5Hour", "per1Week"])
        self.assertEqual(windows[0]["used_percent"], 43.0)
        self.assertEqual(windows[0]["remaining_percent"], 57.0)
        self.assertEqual(windows[1]["used_percent"], 13.0)

        monthly = {
            "data": {
                "DataV2": {
                    "data": {
                        "data": {
                            "per1MonthPercentage": 0.5,
                            "per1MonthResetTime": 1786000000000,
                        }
                    }
                }
            }
        }
        with patch.object(usage, "_get_token_plan_console_token", return_value="token"), \
             patch.object(usage, "_token_plan_console_request", return_value=monthly):
            data = usage._fetch_token_plan_usage()
        self.assertTrue(data["has_quota"])
        self.assertEqual(data["used_percent"], 50.0)
        self.assertEqual(data["remaining_percent"], 50.0)
        self.assertEqual(data["primary"]["key"], "per1Month")

    def test_token_plan_credentials_and_console_token_are_read_from_env_file(self):
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / "token-plan.env"
            env_file.write_text(
                "API_GPT_TOKEN_PLAN=sk-sp-test\n"
                "ALIBABA_CLOUD_ACCESS_KEY_ID=test-ak\n"
                "ALIBABA_CLOUD_ACCESS_KEY_SECRET=test-secret\n"
            )
            with patch.object(usage, "TOKEN_PLAN_ENV", env_file), \
                 patch.dict(usage.os.environ, {}, clear=True):
                self.assertEqual(
                    usage._token_plan_credentials(),
                    {
                        "access_key_id": "test-ak",
                        "access_key_secret": "test-secret",
                        "security_token": "",
                    },
                )
            env_file.write_text("TOKEN_PLAN_CONSOLE_ACCESS_TOKEN=direct-token\n")
            with patch.object(usage, "TOKEN_PLAN_ENV", env_file), \
                 patch.dict(usage.os.environ, {}, clear=True):
                self.assertEqual(usage._token_plan_console_token(), "direct-token")

    def test_token_plan_missing_credentials_reports_configuration_error(self):
        with patch.object(usage, "_token_plan_console_token", return_value=""), \
             patch.object(usage, "_token_plan_credentials", return_value={}), \
             patch.object(usage, "_TOKEN_PLAN_TOKEN_CACHE", None):
            with self.assertRaises(RuntimeError) as context:
                usage._fetch_token_plan_usage()
        self.assertIn("未配置阿里云 AccessKey", str(context.exception))

    def test_acs3_headers_match_reference_signature(self):
        headers = usage._acs3_headers(
            "test-ak",
            "test-secret",
            "GenerateCLIAccessToken",
            "2026-02-10",
            "modelstudio.cn-beijing.aliyuncs.com",
            "/modelstudio/cli/generateAccessToken",
            date="2026-01-01T12:00:00Z",
            nonce="00000000-0000-4000-8000-000000000000",
        )
        self.assertEqual(
            headers["authorization"],
            "ACS3-HMAC-SHA256 Credential=test-ak,"
            "SignedHeaders=content-type;host;x-acs-action;x-acs-content-sha256;"
            "x-acs-date;x-acs-signature-nonce;x-acs-version,"
            "Signature=55fffb28bfd2d9611503e2a5f86d0c77372e9617b7b65fcdc968efcb044349cc",
        )
        self.assertEqual(headers["x-acs-action"], "GenerateCLIAccessToken")
        self.assertEqual(headers["x-acs-version"], "2026-02-10")

    def test_live_token_counter_reads_latest_cumulative_output_tokens(self):
        with tempfile.TemporaryDirectory() as directory:
            sessions = Path(directory) / "sessions"
            sessions.mkdir()
            path = sessions / "rollout-2026-12-23T01-00-00-01a2a100-thread.jsonl"
            events = [
                {"timestamp": "2026-12-23T01:00:01.000Z", "type": "token_usage_record",
                 "payload": {"model": "deepseek-flash", "thread_token_usage": {"output_tokens": 100}}},
                {"timestamp": "2026-12-23T01:00:05.250Z", "type": "token_usage_record",
                 "payload": {"model": "deepseek-flash", "thread_token_usage": {"output_tokens": 250}}},
            ]
            path.write_text("\n".join(json.dumps(event) for event in events) + "\n")
            with patch.object(usage, "SESSIONS", sessions):
                counter = usage.live_token_counter()
        self.assertEqual(counter["tokens"], 250)
        self.assertEqual(counter["model"], "deepseek-flash")
        self.assertEqual(counter["session_file"], path.name)
        self.assertIsNotNone(counter["timestamp"])

    def test_live_speed_sampler_computes_rolling_window_speed(self):
        sampler = usage.LiveSpeedSampler(window=10.0)
        counter = {"tokens": 100, "session_file": "session.jsonl"}
        self.assertEqual(sampler.update(counter, now=1000), 0.0)
        self.assertEqual(
            sampler.update({"tokens": 600, "session_file": "session.jsonl"}, now=1005), 100.0
        )
        self.assertEqual(
            sampler.update({"tokens": 1100, "session_file": "session.jsonl"}, now=1010), 100.0
        )
        idle = sampler.update({"tokens": 1100, "session_file": "session.jsonl"}, now=1020)
        self.assertEqual(idle, 0.0)
        self.assertEqual(
            sampler.update({"tokens": 50, "session_file": "other.jsonl"}, now=1025), 0.0
        )
        self.assertIsNone(sampler.update(None, now=1030))

    def test_read_live_speed_parses_gateway_monitor_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "live-speed.json"
            path.write_text(json.dumps({
                "updated_at": time.time(),
                "tokens_per_second": 123.4,
                "active": True,
                "model": "token-plan-auto",
                "estimated_tokens": 500,
                "elapsed": 4.2,
                "ttft": 0.8,
                "series": [[1.0, 10.0], [2.0, 123.4], ["bad", 1]],
            }))
            with patch.object(usage, "LIVE_SPEED_FILE", path):
                live = usage.read_live_speed()
        self.assertTrue(live["fresh"])
        self.assertEqual(live["tokens_per_second"], 123.4)
        self.assertTrue(live["active"])
        self.assertEqual(live["series"], [(1.0, 10.0), (2.0, 123.4)])

    def test_read_speed_heatmap_parses_valid_buckets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "speed-heatmap.json"
            path.write_text(json.dumps({
                "values": [
                    [1000, 50.5],
                    [1004, 0],
                    [1008, "bad"],
                    [1012, 120],
                ]
            }))
            with patch.object(usage, "LIVE_HEATMAP_FILE", path):
                values = usage.read_speed_heatmap()
        self.assertEqual(values, [(1000.0, 50.5), (1012.0, 120.0)])

    def test_get_speed_prefers_fresh_gateway_monitor_speed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "live-speed.json"
            path.write_text(json.dumps({
                "updated_at": time.time(),
                "tokens_per_second": 150.0,
                "active": True,
                "model": "token-plan-auto",
                "series": [[1.0, 150.0]],
            }))
            with patch.object(usage, "LIVE_SPEED_FILE", path), \
                 patch.object(usage, "SESSIONS", Path(directory) / "missing"):
                speed = usage.get_speed()
        self.assertEqual(speed["live"]["tokens_per_second"], 150.0)
        self.assertEqual(speed["live"]["source"], "gateway")
        self.assertEqual(usage.speed_value(speed), "150 tok/s")

    def test_speed_value_falls_back_to_latest_turn_when_idle(self):
        speed = {
            "latest": {
                "tokens_per_second": 68.0,
                "decode_tokens_per_second": 70.0,
                "output_tokens": 100,
            },
            "live": {"tokens_per_second": 0.0, "tokens": 100, "active": False},
        }
        self.assertEqual(usage.speed_value(speed), "68 tok/s")
        self.assertIn("空闲", usage.speed_detail(speed))

    def test_token_plan_permission_error_has_actionable_hint(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {
                        "data": {
                            "success": False,
                            "errorCode": "BailianGateway.Team.NotAuthorised",
                        }
                    }
                ).encode()

        with patch.object(usage, "_open", return_value=Response()):
            with self.assertRaises(RuntimeError) as context:
                usage._token_plan_console_request("token")
        message = str(context.exception)
        self.assertIn("AliyunTokenPlanReadOnlyAccess", message)
        self.assertIn("主账号 AccessKey", message)

    def test_token_plan_empty_quota_data_has_no_quota(self):
        with patch.object(usage, "_get_token_plan_console_token", return_value="token"), \
             patch.object(
                 usage,
                 "_token_plan_console_request",
                 return_value={"data": {"DataV2": {"data": {"data": {}}}}},
             ):
            data = usage._fetch_token_plan_usage()
        self.assertFalse(data["has_quota"])
        self.assertEqual(data["windows"], [])

    def test_usage_requests_use_current_system_proxy(self):
        request = usage.urllib.request.Request(usage.DEEPSEEK_URL)
        settings = {
            "http_proxy": "http://127.0.0.1:7897",
            "https_proxy": "http://127.0.0.1:7897",
            "no_proxy": "127.0.0.1,localhost,::1",
        }
        with patch.object(usage.system_proxy, "apply_to_environ", return_value=settings) as apply, \
             patch.object(usage.urllib.request, "ProxyHandler") as proxy_handler, \
             patch.object(usage.urllib.request, "build_opener") as build_opener:
            usage._open(request)
        apply.assert_called_once_with()
        proxy_handler.assert_called_once_with({"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"})
        build_opener.return_value.open.assert_called_once_with(request, timeout=usage.HTTP_TIMEOUT)


if __name__ == "__main__":
    unittest.main()
