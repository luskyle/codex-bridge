#!/usr/bin/env python3
"""Codex statusline provider and MCP App for DeepSeek/Copilot usage."""

from __future__ import annotations

import json
import sys

import usage
from usage_dashboard import build_dashboard_html

STATUSLINE_URI = "ui://copilot-chatgpt/statusline"
DASHBOARD_URI = "ui://copilot-chatgpt/dashboard"
TOOL_NAME = "usage_status"

TOOL = {
    "name": TOOL_NAME,
    "title": "DeepSeek + Token Plan + Copilot 用量",
    "description": (
        "Show DeepSeek account balance, Aliyun Token Plan remaining quota, "
        "GitHub Copilot remaining quota, and recent Codex token generation speed "
        "as an interactive panel."
    ),
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "annotations": {"readOnlyHint": True},
    "_meta": {
        "openai/ui": {
            "entrypoints": [{"type": "statusline", "resourceUri": STATUSLINE_URI}]
        },
        "ui": {"resourceUri": DASHBOARD_URI, "preferredModelDisplayMode": "fullscreen"},
    },
}


def _thread_id(params: dict) -> str | None:
    meta = params.get("_meta")
    if isinstance(meta, dict):
        for key in (
            "com.openai/codex-thread-id",
            "com.openai/thread-id",
            "codexThreadId",
            "codex_thread_id",
            "thread_id",
            "threadId",
        ):
            value = meta.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _text(color: str | None, *children) -> dict:
    props = {"color": color} if color else {}
    return {"type": "text", "props": props, "children": list(children)}


def render_statusline(state: dict) -> dict:
    thread = state.get("thread") if isinstance(state, dict) else {}
    if not isinstance(thread, dict):
        thread = {}
    thread_id = thread.get("id") if isinstance(thread.get("id"), str) else None
    model = {}
    if isinstance(thread.get("model"), dict):
        model = thread["model"]
    model_name = str(model.get("display_name") or model.get("id") or "Codex")
    snapshot = usage.usage_snapshot(thread_id)
    deepseek = snapshot.get("deepseek") or {}
    copilot = snapshot.get("copilot") or {}
    token_plan = snapshot.get("token_plan") or {}
    speed = snapshot.get("speed")

    children: list[dict] = [_text("status-model", model_name)]
    if deepseek.get("ok"):
        children.append(_text("status-usage", usage.deepseek_summary(deepseek)))
    else:
        children.append(
            {
                "type": "badge",
                "props": {"color": "danger"},
                "children": ["DeepSeek 不可用"],
            }
        )

    if copilot.get("ok"):
        summary = usage.copilot_summary(copilot)
        premium = copilot.get("premium") or {}
        if premium.get("unlimited"):
            children.append(_text("status-limit", summary))
        elif not premium.get("has_quota", True) or usage._to_float(premium.get("percent_remaining")) <= 0:
            children.append(
                {"type": "badge", "props": {"color": "danger"}, "children": [summary]}
            )
        elif usage._to_float(premium.get("percent_remaining")) < 15:
            children.append(
                {"type": "badge", "props": {"color": "warning"}, "children": [summary]}
            )
        else:
            children.append(_text("status-limit", summary))
    else:
        children.append(
            {"type": "badge", "props": {"color": "danger"}, "children": ["Copilot 不可用"]}
        )

    if token_plan.get("ok"):
        summary = usage.token_plan_summary(token_plan)
        if not token_plan.get("has_quota"):
            children.append(_text("status-metadata", summary))
        else:
            remaining = usage._to_float(token_plan.get("remaining_percent"))
            if remaining <= 0:
                children.append(
                    {"type": "badge", "props": {"color": "danger"}, "children": [summary]}
                )
            elif remaining < 15:
                children.append(
                    {"type": "badge", "props": {"color": "warning"}, "children": [summary]}
                )
            else:
                children.append(_text("status-limit", summary))
    else:
        error = str(token_plan.get("error") or "")
        if "未配置" in error:
            children.append(_text("status-metadata", "Token Plan 未配置"))
        else:
            children.append(
                {"type": "badge", "props": {"color": "danger"}, "children": ["Token Plan 不可用"]}
            )

    latest = (speed or {}).get("latest") if isinstance(speed, dict) else None
    speed_number = usage.speed_number(speed)
    if speed_number is not None:
        speed_text = f"{speed_number:.0f} tok/s"
        parts = [{"type": "bold", "children": [speed_text]}]
        if isinstance(latest, dict) and latest.get("output_tokens"):
            parts.append(f" · {latest['output_tokens']} tok")
        children.append(
            {"type": "text", "props": {"color": "status-progress"}, "children": parts}
        )
    else:
        children.append(_text("status-metadata", "暂无速度"))

    return {
        "type": "row",
        "props": {"gap": 1, "rowGap": 0, "wrap": "wrap"},
        "children": children,
    }


def _summary_text(snapshot: dict) -> str:
    deepseek = snapshot.get("deepseek") or {}
    copilot = snapshot.get("copilot") or {}
    token_plan = snapshot.get("token_plan") or {}
    speed = snapshot.get("speed")
    lines = [f"{usage.deepseek_summary(deepseek)}（{usage.deepseek_detail(deepseek)}）"]
    lines.append(f"{usage.token_plan_summary(token_plan)}（{usage.token_plan_detail(token_plan)}）")
    reset = f"（重置 {copilot.get('reset_date')}）" if copilot.get("ok") and copilot.get("reset_date") else ""
    lines.append(f"{usage.copilot_summary(copilot)}{reset}")
    lines.append(f"Token 速度: {usage.speed_value(speed)}（{usage.speed_detail(speed)}）")
    return "\n".join(lines)


def respond(method: str, params: dict):
    if method == "initialize":
        return {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": "copilot-usage", "version": "1.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call":
        if params.get("name") != TOOL_NAME:
            raise ValueError("Unknown tool name")
        snapshot = usage.usage_snapshot(_thread_id(params))
        return {
            "content": [{"type": "text", "text": _summary_text(snapshot)}],
            "structuredContent": snapshot,
            "_meta": {"ui": {"resourceUri": DASHBOARD_URI}},
        }
    if method == "resources/list":
        return {
            "resources": [
                {
                    "name": "statusline",
                    "description": "DeepSeek balance, Token Plan quota, Copilot quota and token speed for the Codex statusline",
                    "uri": STATUSLINE_URI,
                    "mimeType": "application/json",
                },
                {
                    "name": "dashboard",
                    "description": "Interactive usage and token speed dashboard",
                    "uri": DASHBOARD_URI,
                    "mimeType": "text/html;profile=mcp-app",
                },
            ]
        }
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read":
        uri = params.get("uri")
        if uri == STATUSLINE_URI:
            state = (params.get("_meta") or {}).get("com.openai/codex-statusline-state", {})
            if not isinstance(state, dict):
                state = {}
            return {
                "contents": [
                    {
                        "uri": STATUSLINE_URI,
                        "mimeType": "application/json",
                        "text": json.dumps(render_statusline(state), ensure_ascii=False),
                    }
                ]
            }
        if uri == DASHBOARD_URI:
            snapshot = usage.cached_snapshot(_thread_id(params))
            return {
                "contents": [
                    {
                        "uri": DASHBOARD_URI,
                        "mimeType": "text/html;profile=mcp-app",
                        "text": build_dashboard_html(snapshot),
                    }
                ]
            }
        raise ValueError("Unknown resource URI")
    raise KeyError(method)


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
            print(f"copilot-usage error: {error}", file=sys.stderr, flush=True)
            reply["error"] = {"code": -32603, "message": "Internal error"}
        print(json.dumps(reply, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
