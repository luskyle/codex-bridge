import json
import tempfile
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
        self.assertIn("usage.json", html)

        tool = usage_mcp.respond("tools/list", {})["tools"][0]
        self.assertEqual(tool["_meta"]["ui"]["resourceUri"], usage_mcp.DASHBOARD_URI)
        self.assertEqual(tool["_meta"]["openai/ui"]["entrypoints"][0]["type"], "statusline")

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
