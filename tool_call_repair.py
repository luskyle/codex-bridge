"""Repair tool-call ordering in Responses API histories before forwarding."""

from __future__ import annotations

import logging
from collections import deque
from typing import Any

from litellm.integrations.custom_logger import CustomLogger

logger = logging.getLogger(__name__)

MISSING_TOOL_OUTPUT = (
    "Tool output unavailable: the tool call did not finish before this request was sent."
)

_CALL_OUTPUT_TYPES: dict[str, str] = {
    "function_call": "function_call_output",
    "custom_tool_call": "custom_tool_call_output",
    "computer_call": "computer_call_output",
    "shell_call": "shell_call_output",
    "apply_patch_call": "apply_patch_call_output",
}
_OUTPUT_CALL_TYPES = {output: call for call, output in _CALL_OUTPUT_TYPES.items()}


def _call_id(item: object) -> str | None:
    if not isinstance(item, dict):
        return None
    call_id = item.get("call_id")
    return call_id if isinstance(call_id, str) and call_id else None


def _call_type(item: object) -> str | None:
    if not isinstance(item, dict):
        return None
    item_type = item.get("type")
    return item_type if isinstance(item_type, str) and item_type in _CALL_OUTPUT_TYPES else None


def _output_type(item: object) -> str | None:
    if not isinstance(item, dict):
        return None
    item_type = item.get("type")
    return item_type if isinstance(item_type, str) and item_type in _OUTPUT_CALL_TYPES else None


def _missing_output(call_type: str, call_id: str) -> dict[str, Any] | None:
    output_type = _CALL_OUTPUT_TYPES.get(call_type)
    if output_type in {"function_call_output", "custom_tool_call_output"}:
        return {"type": output_type, "call_id": call_id, "output": MISSING_TOOL_OUTPUT}
    if output_type == "apply_patch_call_output":
        return {
            "type": output_type,
            "call_id": call_id,
            "status": "failed",
            "output": MISSING_TOOL_OUTPUT,
        }
    return None


def repair_tool_call_history(items: list[Any]) -> list[Any]:
    """Keep every tool call adjacent to its outputs and fill in missing outputs."""
    pending_outputs: dict[str, deque[Any]] = {}
    has_tool_items = False
    for item in items:
        call_id = _call_id(item)
        if call_id is None:
            continue
        if _output_type(item) is not None:
            pending_outputs.setdefault(call_id, deque()).append(item)
            has_tool_items = True
        elif _call_type(item) is not None:
            has_tool_items = True
    if not has_tool_items:
        return items

    repaired: list[Any] = []
    index = 0
    while index < len(items):
        item = items[index]
        call_id = _call_id(item)
        call_type = _call_type(item)
        if call_id is not None and call_type is not None:
            calls: list[tuple[Any, str, str]] = []
            while index < len(items):
                current = items[index]
                current_id = _call_id(current)
                current_type = _call_type(current)
                if current_id is None or current_type is None:
                    break
                calls.append((current, current_id, current_type))
                index += 1
            resolved: list[tuple[Any, Any]] = []
            for call_item, current_id, current_type in calls:
                queue = pending_outputs.get(current_id)
                output = queue.popleft() if queue else _missing_output(current_type, current_id)
                if output is not None:
                    resolved.append((call_item, output))
            repaired.extend(call_item for call_item, _ in resolved)
            repaired.extend(output for _, output in resolved)
            continue
        if call_id is not None and _output_type(item) is not None:
            index += 1
            continue
        repaired.append(item)
        index += 1

    if len(repaired) == len(items) and all(new is old for new, old in zip(repaired, items)):
        return items
    return repaired


def repair_responses_request(data: dict[str, Any]) -> bool:
    if not isinstance(data, dict) or data.get("previous_response_id"):
        return False
    items = data.get("input")
    if not isinstance(items, list):
        return False
    repaired = repair_tool_call_history(items)
    if repaired is items:
        return False
    data["input"] = repaired
    return True


class ToolCallRepairCallback(CustomLogger):
    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        if isinstance(data, dict) and "responses" in str(call_type):
            if repair_responses_request(data):
                logger.debug("Repaired Responses API tool-call history.")
        return data


proxy_handler_instance = ToolCallRepairCallback()
