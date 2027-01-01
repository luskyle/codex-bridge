import unittest
from unittest.mock import patch

import codex_bridge_plugin
import token_plan_media_mcp as media_mcp
import usage_mcp


class CodexBridgePluginTests(unittest.TestCase):
    def test_one_mcp_server_exposes_usage_and_media_tools(self):
        info = codex_bridge_plugin.respond("initialize", {})
        self.assertEqual(info["serverInfo"]["name"], "codex-bridge")
        names = {tool["name"] for tool in codex_bridge_plugin.respond("tools/list", {})["tools"]}
        self.assertIn("usage_status", names)
        self.assertIn("token_plan_generate_image", names)
        self.assertIn("token_plan_submit_video", names)
        self.assertEqual(len(names), 1 + len(media_mcp.TOOL_DEFINITIONS))

    def test_usage_resources_still_work_through_combined_server(self):
        result = codex_bridge_plugin.respond(
            "resources/list", {}
        )
        self.assertEqual(
            {entry["uri"] for entry in result["resources"]},
            {usage_mcp.STATUSLINE_URI, usage_mcp.DASHBOARD_URI},
        )

    def test_tool_calls_are_routed_to_the_owning_implementation(self):
        with patch.object(usage_mcp, "respond", return_value={"usage": True}) as usage_call:
            self.assertEqual(
                codex_bridge_plugin.respond(
                    "tools/call", {"name": "usage_status", "arguments": {}}
                ),
                {"usage": True},
            )
        usage_call.assert_called_once()

        with patch.object(media_mcp, "call_tool", return_value={"media": True}) as media_call:
            self.assertEqual(
                codex_bridge_plugin.respond(
                    "tools/call",
                    {"name": "token_plan_generate_image", "arguments": {"prompt": "猫"}},
                ),
                {"media": True},
            )
        media_call.assert_called_once_with("token_plan_generate_image", {"prompt": "猫"})


if __name__ == "__main__":
    unittest.main()
