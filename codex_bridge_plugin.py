#!/usr/bin/env python3
"""Codex Bridge MCP server: usage dashboard, Token Plan media and Copilot image models."""

from __future__ import annotations

import json
import sys
from typing import Any

import token_plan_media_mcp as media_mcp
import usage_mcp


TOOLS = [usage_mcp.TOOL, *media_mcp.TOOL_DEFINITIONS]


def respond(method: str, params: dict):
    if method == "initialize":
        return {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": "codex-bridge", "version": "1.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        name = params.get("name")
        if name == usage_mcp.TOOL_NAME:
            return usage_mcp.respond(method, params)
        if name in media_mcp._callable_tools():
            return media_mcp.call_tool(str(name), params.get("arguments") or {})
        raise ValueError(f"Unknown tool name: {name}")
    return usage_mcp.respond(method, params)


def main() -> None:
    for line in sys.stdin.buffer:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or not isinstance(request.get("method"), str):
                reply["error"] = {"code": -32600, "message": "Invalid request"}
            elif "id" not in request:
                continue
            else:
                reply["id"] = request["id"]
                reply["result"] = respond(request["method"], request.get("params") or {})
        except json.JSONDecodeError:
            reply["error"] = {"code": -32700, "message": "Parse error"}
        except KeyError:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        except (TypeError, ValueError, AttributeError) as error:
            reply["error"] = {"code": -32602, "message": f"Invalid parameters: {error}"}
        except Exception as error:
            print(f"codex-bridge error: {error}", file=sys.stderr, flush=True)
            reply["error"] = {"code": -32603, "message": "Internal error"}
        print(json.dumps(reply, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
