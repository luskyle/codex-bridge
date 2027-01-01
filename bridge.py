#!/usr/bin/env python3
"""Maintain a local LiteLLM bridge and a Codex model catalog."""

from __future__ import annotations

import argparse
import copy
import fcntl
import getpass
import hashlib
import json
import os
import plistlib
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import system_proxy
import token_plan_media

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
os.environ["LITELLM_TELEMETRY"] = "False"

import tomlkit
import yaml

IS_MACOS = sys.platform == "darwin"
HOME = Path.home()
CONFIG = HOME / ".config" / "copilot-chatgpt"
CODEX = HOME / ".codex"
CONFIG_FILE = CONFIG / "config.yaml"
CATALOG_FILE = CODEX / "models.json"
STATE_FILE = CONFIG / "managed-models.json"
SERVICE_FILE = HOME / ".config/systemd/user/copilot-chatgpt.service"
SYNC_SERVICE = HOME / ".config/systemd/user/copilot-chatgpt-sync.service"
TIMER_FILE = HOME / ".config/systemd/user/copilot-chatgpt-sync.timer"
USAGE_SERVICE = HOME / ".config/systemd/user/copilot-chatgpt-usage.service"
GATEWAY_LABEL = "com.copilot-chatgpt.gateway"
SYNC_LABEL = "com.copilot-chatgpt.sync"
USAGE_LABEL = "com.copilot-chatgpt.usage"
LAUNCH_GATEWAY = HOME / "Library/LaunchAgents" / f"{GATEWAY_LABEL}.plist"
LAUNCH_SYNC = HOME / "Library/LaunchAgents" / f"{SYNC_LABEL}.plist"
LAUNCH_USAGE = HOME / "Library/LaunchAgents" / f"{USAGE_LABEL}.plist"
LOG_DIR = HOME / "Library/Logs/copilot-chatgpt"
TOKEN_FILE = CONFIG / "github-token/access-token"
ENV_FILE = CONFIG / "service.env"
DEEPSEEK_ENV = CONFIG / "deepseek.env"
TOKEN_PLAN_ENV = CONFIG / "token-plan.env"
DEEPSEEK_KEY_ENV = "API_GPT_DEEPSEEK"
TOKEN_PLAN_KEY_ENV = "API_GPT_TOKEN_PLAN"
PORT = 41437
USAGE_PORT = 41438
PLUGIN_NAME = "codex-bridge"
PLUGIN_MARKETPLACE = "codex-copilot-deepseek"
PLUGIN_VERSION = "1.1.0"
TOOL_CALL_REPAIR_MODULE = "tool_call_repair.py"
TOOL_CALL_REPAIR_CALLBACK = "tool_call_repair.proxy_handler_instance"
SPEED_MONITOR_MODULE = "speed_monitor.py"
SPEED_MONITOR_CALLBACK = "speed_monitor.proxy_handler_instance"
MODEL_URL = "https://api.githubcopilot.com/models"
MODEL_RESPONSE_LIMIT = 4 * 1024 * 1024
CHAT_MODEL_EXCLUDE = re.compile(
    r"(?:^|[-_/:])(?:embed(?:ding)?|rerank|tts|asr|speech|audio|whisper|moderation|dall-e|image-generation|video-generation)(?:$|[-_/:])"
)
EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max"}
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_REASONING_EFFORTS = ["low", "high", "max"]
DEEPSEEK_MODELS = {
    "deepseek-flash": {
        "display_name": "DeepSeek-Flash",
        "description": "Latest frontier agentic coding model with image input.",
        "context_window": 1048576,
        "supports_vision": True,
        "supports_search_tool": True,
        "priority": 1,
    },
    "deepseek-v4-pro": {
        "display_name": "DeepSeek-V4-Pro",
        "description": "Most capable frontier agentic coding model.",
        "context_window": 1048576,
        "supports_vision": False,
        "supports_search_tool": False,
        "priority": 2,
    },
}
TOKEN_PLAN_BASE_URL = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
TOKEN_PLAN_MODEL_PREFIX = "token-plan-"
TOKEN_PLAN_KEY_PREFIX = "sk-sp-"
TOKEN_PLAN_PRIORITY_BASE = 10
TOKEN_PLAN_MODELS = {
    "auto": {
        "display_name": "auto",
        "description": "DashScope model: auto",
        "default_reasoning_level": "medium",
        "reasoning_efforts": ["low", "medium", "high", "xhigh"],
        "context_window": 1000000,
        "supports_vision": False,
        "supports_image_detail_original": False,
        "supports_parallel_tool_calls": False,
        "priority": 1,
    },
    "qwen4-max": {
        "display_name": "qwen4-max",
        "description": "DashScope model: qwen4-max",
        "default_reasoning_level": "high",
        "reasoning_efforts": ["low", "high", "xhigh"],
        "context_window": 983616,
        "supports_vision": True,
        "supports_image_detail_original": True,
        "supports_parallel_tool_calls": False,
        "priority": 2,
    },
    "qwen4-35b-a3b": {
        "display_name": "qwen4-35b-a3b",
        "description": "DashScope model: qwen4-35b-a3b",
        "default_reasoning_level": "high",
        "reasoning_efforts": ["low", "high", "xhigh"],
        "context_window": 983616,
        "supports_vision": True,
        "supports_image_detail_original": True,
        "supports_parallel_tool_calls": False,
        "priority": 2,
    },
    "qwen3.8-max": {
        "display_name": "qwen3.8-max",
        "description": "DashScope model: qwen3.8-max",
        "default_reasoning_level": "xhigh",
        "reasoning_efforts": ["low", "medium", "xhigh"],
        "context_window": 983616,
        "supports_vision": True,
        "supports_image_detail_original": True,
        "supports_parallel_tool_calls": False,
        "priority": 3,
    },
    "qwen3.8-flash": {
        "display_name": "qwen3.8-flash",
        "description": "DashScope model: qwen3.8-flash",
        "default_reasoning_level": "xhigh",
        "reasoning_efforts": ["low", "medium", "xhigh"],
        "context_window": 983616,
        "supports_vision": True,
        "supports_image_detail_original": True,
        "supports_parallel_tool_calls": False,
        "priority": 4,
    },
    "qwen3.7-max": {
        "display_name": "qwen3.7-max",
        "description": "DashScope model: qwen3.7-max",
        "default_reasoning_level": "medium",
        "reasoning_efforts": ["low", "medium", "high", "xhigh"],
        "context_window": 1000000,
        "supports_vision": False,
        "supports_image_detail_original": False,
        "supports_parallel_tool_calls": False,
        "priority": 5,
    },
    "qwen3.7-plus": {
        "display_name": "qwen3.7-plus",
        "description": "DashScope model: qwen3.7-plus",
        "default_reasoning_level": "medium",
        "reasoning_efforts": ["low", "medium", "high", "xhigh"],
        "context_window": 1000000,
        "supports_vision": True,
        "supports_image_detail_original": True,
        "supports_parallel_tool_calls": False,
        "priority": 6,
    },
    "qwen3.6-flash": {
        "display_name": "qwen3.6-flash",
        "description": "DashScope model: qwen3.6-flash",
        "default_reasoning_level": "medium",
        "reasoning_efforts": ["low", "medium", "high", "xhigh"],
        "context_window": 1000000,
        "supports_vision": True,
        "supports_image_detail_original": True,
        "supports_parallel_tool_calls": False,
        "priority": 7,
    },
    "glm-5.3": {
        "display_name": "glm-5.3",
        "description": "DashScope model: glm-5.3",
        "default_reasoning_level": "medium",
        "reasoning_efforts": ["low", "medium", "high", "xhigh"],
        "context_window": 1000000,
        "supports_vision": False,
        "supports_image_detail_original": False,
        "supports_parallel_tool_calls": False,
        "priority": 8,
    },
    "glm-5.2": {
        "display_name": "glm-5.2",
        "description": "DashScope model: glm-5.2",
        "default_reasoning_level": "medium",
        "reasoning_efforts": ["low", "medium", "high", "xhigh"],
        "context_window": 1000000,
        "supports_vision": False,
        "supports_image_detail_original": False,
        "supports_parallel_tool_calls": False,
        "priority": 9,
    },
    "deepseek-v4.1-flash": {
        "display_name": "deepseek-v4.1-flash",
        "description": "DashScope model: deepseek-v4.1-flash",
        "default_reasoning_level": "high",
        "reasoning_efforts": ["low", "high", "max"],
        "context_window": 1000000,
        "supports_vision": True,
        "supports_image_detail_original": True,
        "supports_parallel_tool_calls": False,
        "priority": 10,
    },
    "deepseek-v4.1-flash-1017": {
        "display_name": "deepseek-v4.1-flash-1017",
        "description": "DashScope model: deepseek-v4.1-flash-1017",
        "default_reasoning_level": "high",
        "reasoning_efforts": ["high", "max"],
        "context_window": 1000000,
        "supports_vision": True,
        "supports_image_detail_original": True,
        "supports_parallel_tool_calls": False,
        "priority": 11,
    },
    "deepseek-v4.1-flash-1214": {
        "display_name": "deepseek-v4.1-flash-1214",
        "description": "DashScope model: deepseek-v4.1-flash-1214",
        "default_reasoning_level": "high",
        "reasoning_efforts": ["high", "max"],
        "context_window": 1000000,
        "supports_vision": True,
        "supports_image_detail_original": True,
        "supports_parallel_tool_calls": False,
        "priority": 11,
    },
    "deepseek-v4-pro": {
        "display_name": "deepseek-v4-pro",
        "description": "DashScope model: deepseek-v4-pro",
        "default_reasoning_level": "high",
        "reasoning_efforts": ["high", "max"],
        "context_window": 1000000,
        "supports_vision": False,
        "supports_image_detail_original": False,
        "supports_parallel_tool_calls": False,
        "priority": 12,
    },
    "deepseek-v4-pro-0813": {
        "display_name": "deepseek-v4-pro-0813",
        "description": "DashScope model: deepseek-v4-pro-0813",
        "default_reasoning_level": "high",
        "reasoning_efforts": ["low", "high", "max"],
        "context_window": 1000000,
        "supports_vision": False,
        "supports_image_detail_original": False,
        "supports_parallel_tool_calls": False,
        "priority": 13,
    },
    "deepseek-v4-flash-0731": {
        "display_name": "deepseek-v4-flash-0731",
        "description": "DashScope model: deepseek-v4-flash-0731",
        "default_reasoning_level": "high",
        "reasoning_efforts": ["low", "high", "max"],
        "context_window": 1000000,
        "supports_vision": False,
        "supports_image_detail_original": False,
        "supports_parallel_tool_calls": False,
        "priority": 14,
    },
    "glm-5.4": {
        "display_name": "glm-5.4",
        "description": "DashScope model: glm-5.4",
        "default_reasoning_level": "max",
        "reasoning_efforts": ["low", "high", "max"],
        "context_window": 1048576,
        "supports_vision": True,
        "supports_image_detail_original": True,
        "supports_parallel_tool_calls": False,
        "priority": 15,
    },
}
CODEX_INCOMPATIBLE = {
    "grok-4.7": "rejects tool formats sent by Codex 0.178.0-alpha.5",
}
SHELL_PROXY_MARKER = "_CODEX_BRIDGE_SYSTEM_PROXY"
SHELL_HOOK_START = "# >>> codex-copilot-deepseek system proxy >>>"
SHELL_HOOK_END = "# <<< codex-copilot-deepseek system proxy <<<"
GATEWAY_PROXY_START = "# >>> codex-copilot-deepseek gateway proxy >>>"
GATEWAY_PROXY_END = "# <<< codex-copilot-deepseek gateway proxy <<<"


def atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def read_env_value(path: Path, name: str) -> str:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith(name + "="):
                return line.partition("=")[2].strip()
    except OSError:
        pass
    return ""


def write_env_value(path: Path, name: str, value: str) -> None:
    lines: list[str] = []
    if path.exists():
        lines = path.read_text(encoding="utf-8").splitlines()
    updated: list[str] = []
    replaced = False
    for line in lines:
        if line.startswith(name + "="):
            if not replaced:
                updated.append(name + "=" + value)
                replaced = True
            continue
        updated.append(line)
    if not replaced:
        updated.append(name + "=" + value)
    atomic_write(path, "\n".join(updated) + "\n")


def valid_token_plan_key(key: str) -> bool:
    return (
        key.startswith(TOKEN_PLAN_KEY_PREFIX)
        and len(key) > len(TOKEN_PLAN_KEY_PREFIX)
        and not any(c in key for c in "\r\n")
    )


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "Unexpected redirect", headers, fp)


def fetch_models() -> list[dict]:
    from litellm.llms.github_copilot.common_utils import get_copilot_default_headers

    system_proxy.apply_to_environ()
    token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    if not token:
        raise ValueError("The GitHub Copilot token file is empty; run login.")
    request = urllib.request.Request(MODEL_URL, headers=get_copilot_default_headers(token))
    with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as response:
        body = response.read(MODEL_RESPONSE_LIMIT + 1)
    if len(body) > MODEL_RESPONSE_LIMIT:
        raise ValueError("Copilot model response is unexpectedly large.")
    result = json.loads(body)
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise ValueError("Copilot returned an invalid model list.")
    return result["data"]


def provider_api_key(name: str, path: Path) -> str:
    value = os.environ.get(name, "").strip()
    return value or read_env_value(path, name)


def fetch_model_ids(url: str, api_key: str, label: str) -> list[str]:
    if not api_key or any(c in api_key for c in "\r\n"):
        raise ValueError("API key is missing or invalid.")
    system_proxy.apply_to_environ()
    request = urllib.request.Request(
        url,
        headers={"Authorization": "Bearer " + api_key, "Accept": "application/json"},
    )
    with urllib.request.build_opener(NoRedirect).open(request, timeout=20) as response:
        body = response.read(MODEL_RESPONSE_LIMIT + 1)
    if len(body) > MODEL_RESPONSE_LIMIT:
        raise ValueError(f"{label} model response is unexpectedly large.")
    try:
        result = json.loads(body)
    except ValueError as error:
        raise ValueError(f"{label} returned an invalid model list.") from error
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise ValueError(f"{label} returned an invalid model list.")
    ids: list[str] = []
    seen: set[str] = set()
    for item in result["data"]:
        name = item.get("id") if isinstance(item, dict) else None
        if not isinstance(name, str):
            continue
        name = name.strip()
        if (
            not name
            or name in seen
            or any(c in name for c in "\r\n\t ")
            or CHAT_MODEL_EXCLUDE.search(name)
            or token_plan_media.classify_model(name) != "text"
        ):
            continue
        seen.add(name)
        ids.append(name)
    if not ids:
        raise ValueError(f"No compatible {label} models were returned; keeping existing configuration.")
    return ids


def discover_provider_models() -> dict[str, list[str] | None]:
    discovered: dict[str, list[str] | None] = {"deepseek": None, "token_plan": None}
    providers = (
        (
            "deepseek",
            "DeepSeek",
            DEEPSEEK_KEY_ENV,
            DEEPSEEK_ENV,
            DEEPSEEK_BASE_URL.rstrip("/") + "/models",
        ),
        (
            "token_plan",
            "Token Plan",
            TOKEN_PLAN_KEY_ENV,
            TOKEN_PLAN_ENV,
            TOKEN_PLAN_BASE_URL.rstrip("/") + "/models",
        ),
    )
    for key, label, env_name, env_path, url in providers:
        api_key = provider_api_key(env_name, env_path)
        if not api_key:
            continue
        try:
            discovered[key] = fetch_model_ids(url, api_key, label)
        except (OSError, ValueError) as error:
            print(f"{label} model sync skipped: {error}", file=sys.stderr)
    return discovered


def eligible_models(models: list[dict]) -> list[dict]:
    selected = []
    seen = set()
    for model in models:
        if not isinstance(model, dict):
            raise ValueError("Invalid entry in Copilot model list.")
        name = model.get("id")
        if name in CODEX_INCOMPATIBLE:
            print(f"Skipping {name}: {CODEX_INCOMPATIBLE[name]}.", file=sys.stderr)
            continue
        caps = model.get("capabilities") or {}
        supports = caps.get("supports") or {}
        policy = model.get("policy")
        policy = policy.get("state") if isinstance(policy, dict) else policy
        endpoints = model.get("supported_endpoints") or []
        limits = caps.get("limits") or {}
        efforts = supports.get("reasoning_effort")
        if not (
            isinstance(name, str)
            and name
            and model.get("model_picker_enabled") is True
            and policy in (None, "enabled")
            and caps.get("type") == "chat"
            and supports.get("streaming") is True
            and supports.get("tool_calls") is True
            and ("/responses" in endpoints or "/chat/completions" in endpoints)
            and isinstance(limits.get("max_prompt_tokens"), int)
            and limits["max_prompt_tokens"] > 0
            and isinstance(efforts, list)
            and any(e in EFFORTS for e in efforts)
        ):
            continue
        if name in seen:
            raise ValueError(f"Duplicate Copilot model ID: {name}")
        seen.add(name)
        selected.append(model)
    if not selected:
        raise ValueError("No compatible Copilot models were returned; keeping existing configuration.")
    return selected


def deployment(model: dict) -> dict:
    supports = model["capabilities"]["supports"]
    limits = model["capabilities"]["limits"]
    native = "/responses" in model["supported_endpoints"]
    efforts = [effort for effort in supports["reasoning_effort"] if effort in EFFORTS]
    return {
        "model_name": model["id"],
        "litellm_params": {
            "model": "github_copilot/" + model["id"],
            "allowed_openai_params": ["reasoning_effort"],
        },
        "model_info": {
            "mode": "responses" if native else "chat",
            "supported_endpoints": ["/v1/responses" if native else "/v1/chat/completions"],
            "max_input_tokens": limits["max_prompt_tokens"],
            "supports_reasoning": True,
            "supported_reasoning_efforts": efforts,
            "supports_function_calling": True,
            "supports_parallel_function_calling": supports.get("parallel_tool_calls") is True,
            "supports_vision": supports.get("vision") is True,
        },
    }


def catalog_entry(model: dict, priority: int) -> dict:
    from litellm.proxy.common_utils.codex_model_catalog import codex_base_instructions
    from litellm.proxy.common_utils.codex_model_translation import CodexCapabilities, codex_fallback_entry

    supports = model["capabilities"]["supports"]
    limits = model["capabilities"]["limits"]
    capabilities = CodexCapabilities(
        context_window=limits["max_prompt_tokens"],
        supports_vision=supports.get("vision") is True,
        supports_function_calling=True,
        supports_parallel_function_calling=supports.get("parallel_tool_calls") is True,
        supports_reasoning=True,
    )
    entry = codex_fallback_entry(
        slug=model["id"],
        display_name="Copilot " + str(model.get("name") or model["id"]),
        priority=priority,
        capabilities=capabilities,
        instructions=codex_base_instructions(),
        reasoning_efforts=[e for e in supports["reasoning_effort"] if e in EFFORTS],
        client_version="0.164.0",
    )
    return entry.model_dump(mode="json", exclude_none=True)


def deepseek_model_spec(slug: str, priority: int | None = None) -> dict:
    spec = DEEPSEEK_MODELS.get(slug)
    if spec is not None:
        return spec
    return {
        "display_name": slug,
        "description": f"DeepSeek model: {slug}",
        "context_window": 1048576,
        "supports_vision": False,
        "supports_search_tool": False,
        "priority": 200 if priority is None else priority,
    }


def deepseek_route(slug: str, spec: dict | None = None) -> dict:
    spec = spec or deepseek_model_spec(slug)
    return {
        "model_name": slug,
        "litellm_params": {
            "model": "openai/" + slug,
            "api_base": DEEPSEEK_BASE_URL,
            "api_key": "os.environ/" + DEEPSEEK_KEY_ENV,
        },
        "model_info": {
            "mode": "responses",
            "supported_endpoints": ["/v1/responses"],
            "max_input_tokens": spec["context_window"],
            "supports_reasoning": True,
            "supported_reasoning_efforts": DEEPSEEK_REASONING_EFFORTS,
            "supports_function_calling": True,
            "supports_parallel_function_calling": True,
            "supports_vision": spec["supports_vision"],
        },
    }


def deepseek_catalog_entry(slug: str, spec: dict | None = None) -> dict:
    from litellm.proxy.common_utils.codex_model_catalog import codex_base_instructions
    from litellm.proxy.common_utils.codex_model_translation import CodexCapabilities, codex_fallback_entry

    spec = spec or deepseek_model_spec(slug)
    capabilities = CodexCapabilities(
        context_window=spec["context_window"],
        supports_vision=spec["supports_vision"],
        supports_function_calling=True,
        supports_parallel_function_calling=True,
        supports_reasoning=True,
    )
    entry = codex_fallback_entry(
        slug=slug,
        display_name=spec["display_name"],
        priority=spec["priority"],
        capabilities=capabilities,
        instructions=codex_base_instructions(),
        reasoning_efforts=DEEPSEEK_REASONING_EFFORTS,
        client_version="0.164.0",
    ).model_dump(mode="json", exclude_none=True)
    entry.update(
        {
            "description": spec["description"],
            "default_reasoning_level": "high",
            "shell_type": "shell_command",
            "max_context_window": spec["context_window"],
            "effective_context_window_percent": 95,
            "minimal_client_version": "0.164.0",
            "supports_search_tool": spec["supports_search_tool"],
            "supports_image_detail_original": spec["supports_vision"],
            "web_search_tool_type": "text",
            "support_verbosity": True,
            "default_verbosity": "low",
            "default_reasoning_summary": "none",
            "reasoning_summary_format": "experimental",
        }
    )
    return entry


def token_plan_model_spec(slug: str, priority: int | None = None) -> dict:
    spec = TOKEN_PLAN_MODELS.get(slug)
    if spec is not None:
        return spec
    return {
        "display_name": slug,
        "description": f"DashScope model: {slug}",
        "default_reasoning_level": "medium",
        "reasoning_efforts": ["low", "medium", "high", "xhigh"],
        "context_window": 1000000,
        "supports_vision": False,
        "supports_image_detail_original": False,
        "supports_parallel_tool_calls": False,
        "priority": 200 if priority is None else priority,
    }


def token_plan_route(slug: str, spec: dict | None = None) -> dict:
    spec = spec or token_plan_model_spec(slug)
    return {
        "model_name": TOKEN_PLAN_MODEL_PREFIX + slug,
        "litellm_params": {
            "model": "openai/" + slug,
            "api_base": TOKEN_PLAN_BASE_URL,
            "api_key": "os.environ/" + TOKEN_PLAN_KEY_ENV,
        },
        "model_info": {
            "mode": "responses",
            "supported_endpoints": ["/v1/responses"],
            "max_input_tokens": spec["context_window"],
            "supports_reasoning": True,
            "supported_reasoning_efforts": spec["reasoning_efforts"],
            "supports_function_calling": True,
            "supports_parallel_function_calling": spec["supports_parallel_tool_calls"],
            "supports_vision": spec["supports_vision"],
        },
    }


def token_plan_catalog_entry(slug: str, spec: dict | None = None) -> dict:
    from litellm.proxy.common_utils.codex_model_catalog import codex_base_instructions
    from litellm.proxy.common_utils.codex_model_translation import CodexCapabilities, codex_fallback_entry

    spec = spec or token_plan_model_spec(slug)
    capabilities = CodexCapabilities(
        context_window=spec["context_window"],
        supports_vision=spec["supports_vision"],
        supports_function_calling=True,
        supports_parallel_function_calling=spec["supports_parallel_tool_calls"],
        supports_reasoning=True,
    )
    entry = codex_fallback_entry(
        slug=TOKEN_PLAN_MODEL_PREFIX + slug,
        display_name="Token Plan " + spec["display_name"],
        priority=TOKEN_PLAN_PRIORITY_BASE + spec["priority"],
        capabilities=capabilities,
        instructions=codex_base_instructions(),
        reasoning_efforts=spec["reasoning_efforts"],
        client_version="0.164.0",
    ).model_dump(mode="json", exclude_none=True)
    entry.update(
        {
            "description": spec["description"],
            "default_reasoning_level": spec["default_reasoning_level"],
            "shell_type": "default",
            "max_context_window": spec["context_window"],
            "effective_context_window_percent": 95,
            "minimal_client_version": "0.164.0",
            "supports_image_detail_original": spec["supports_image_detail_original"],
            "supports_parallel_tool_calls": spec["supports_parallel_tool_calls"],
            "supports_reasoning_summaries": False,
            "supports_reasoning_summary_parameter": False,
            "support_verbosity": False,
            "truncation_policy": {"mode": "bytes", "limit": 10000},
        }
    )
    return entry


def ensure_codex_catalog() -> None:
    existing_text: str | None = None
    catalog: dict
    if CATALOG_FILE.exists():
        existing_text = CATALOG_FILE.read_text(encoding="utf-8")
        try:
            catalog = json.loads(existing_text)
        except json.JSONDecodeError as error:
            raise RuntimeError(f"Codex 模型目录不是有效的 JSON：{CATALOG_FILE}") from error
        if not isinstance(catalog, dict) or not isinstance(catalog.get("models"), list):
            raise RuntimeError(f"Codex 模型目录格式无效：{CATALOG_FILE}")
    else:
        catalog = {"models": []}
    entries = catalog["models"]
    if not all(isinstance(item, dict) for item in entries):
        raise RuntimeError(f"Codex 模型目录包含无效条目：{CATALOG_FILE}")
    present = {item.get("slug") for item in entries}
    missing = [slug for slug in DEEPSEEK_MODELS if slug not in present]
    missing_token_plan = [
        slug for slug in TOKEN_PLAN_MODELS if TOKEN_PLAN_MODEL_PREFIX + slug not in present
    ]
    if not missing and not missing_token_plan and existing_text is not None:
        return
    for slug in missing:
        entries.append(deepseek_catalog_entry(slug))
    for slug in missing_token_plan:
        entries.append(token_plan_catalog_entry(slug))
    text = json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"
    if text != existing_text:
        CATALOG_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(CATALOG_FILE, text)
        print(f"Added provider models to Codex catalog: {CATALOG_FILE}")


def _matches_provider_route(route: dict, base_url: str) -> bool:
    params = route.get("litellm_params")
    if not isinstance(params, dict):
        return False
    model = params.get("model")
    api_base = params.get("api_base")
    return (
        isinstance(model, str)
        and model.startswith("openai/")
        and isinstance(api_base, str)
        and api_base.rstrip("/") == base_url.rstrip("/")
    )


def _ensure_provider_models(
    config: dict,
    catalog: dict,
    *,
    label: str,
    prefix: str,
    builtin_slugs: tuple[str, ...],
    discovered: list[str] | None,
    base_url: str,
    route_builder,
    entry_builder,
) -> None:
    routes = config.get("model_list")
    entries = catalog.get("models")
    if not isinstance(routes, list) or not isinstance(entries, list):
        raise ValueError("Gateway or catalog model list is invalid.")
    if not all(isinstance(route, dict) for route in routes):
        raise ValueError(f"Invalid gateway route for {label}.")
    if not all(isinstance(entry, dict) for entry in entries):
        raise ValueError(f"Invalid catalog entry for {label}.")
    route_by_name = {route.get("model_name"): route for route in routes}
    entry_by_slug = {entry.get("slug"): entry for entry in entries}
    builtin_names = {prefix + slug for slug in builtin_slugs}
    if discovered is not None and not discovered:
        discovered = None
    slugs = list(dict.fromkeys(builtin_slugs if discovered is None else discovered))
    active: set[str] = set()
    for index, slug in enumerate(slugs):
        name = prefix + slug
        route = route_by_name.get(name)
        if (
            route is not None
            and name not in builtin_names
            and not _matches_provider_route(route, base_url)
        ):
            print(f"Skipping {name}: the name is already used by an unmanaged entry.", file=sys.stderr)
            continue
        priority = 200 + index
        if route is None:
            route = route_builder(slug, priority)
            routes.append(route)
            route_by_name[name] = route
        entry = entry_by_slug.get(name)
        if entry is None:
            entry = entry_builder(slug, priority)
            entry["visibility"] = "list"
            entries.append(entry)
            entry_by_slug[name] = entry
        elif entry.get("visibility") == "hide":
            entry["visibility"] = "list"
        active.add(name)
    if discovered is not None:
        managed = set(builtin_names)
        managed.update(
            route.get("model_name")
            for route in routes
            if isinstance(route.get("model_name"), str)
            and _matches_provider_route(route, base_url)
        )
        for entry in entries:
            slug = entry.get("slug")
            if slug in managed and slug not in active:
                entry["visibility"] = "hide"


def ensure_deepseek_models(
    config: dict, catalog: dict, models: list[str] | None = None
) -> None:
    _ensure_provider_models(
        config,
        catalog,
        label="DeepSeek",
        prefix="",
        builtin_slugs=tuple(DEEPSEEK_MODELS),
        discovered=models,
        base_url=DEEPSEEK_BASE_URL,
        route_builder=lambda slug, priority: deepseek_route(
            slug, deepseek_model_spec(slug, priority)
        ),
        entry_builder=lambda slug, priority: deepseek_catalog_entry(
            slug, deepseek_model_spec(slug, priority)
        ),
    )


def ensure_token_plan_models(
    config: dict, catalog: dict, models: list[str] | None = None
) -> None:
    _ensure_provider_models(
        config,
        catalog,
        label="Token Plan",
        prefix=TOKEN_PLAN_MODEL_PREFIX,
        builtin_slugs=tuple(TOKEN_PLAN_MODELS),
        discovered=models,
        base_url=TOKEN_PLAN_BASE_URL,
        route_builder=lambda slug, priority: token_plan_route(
            slug, token_plan_model_spec(slug, priority)
        ),
        entry_builder=lambda slug, priority: token_plan_catalog_entry(
            slug, token_plan_model_spec(slug, priority)
        ),
    )


def merge(config: dict, catalog: dict, state: dict, models: list[dict]) -> tuple[dict, dict, dict]:
    config = copy.deepcopy(config)
    catalog = copy.deepcopy(catalog)
    routes = config["model_list"]
    entries = catalog["models"]
    if not isinstance(routes, list) or not isinstance(entries, list):
        raise ValueError("Gateway or catalog model list is invalid.")
    saved = state.get("models", [])
    if not isinstance(saved, list) or not all(isinstance(item, str) for item in saved):
        raise ValueError("Invalid managed model state.")
    managed = set(saved)
    for route in routes:
        if not isinstance(route, dict):
            raise ValueError("Invalid gateway route.")
        slug = route.get("model_name")
        upstream = (route.get("litellm_params") or {}).get("model")
        if isinstance(slug, str) and upstream == "github_copilot/" + slug:
            managed.add(slug)
    route_names = [r.get("model_name") for r in routes]
    entry_names = [e.get("slug") for e in entries]
    if len(set(route_names)) != len(route_names) or len(set(entry_names)) != len(entry_names):
        raise ValueError("Duplicate routes or catalog entries require manual resolution.")
    current = set()
    for priority, model in enumerate(eligible_models(models), start=100):
        slug = model["id"]
        if slug not in managed and (slug in route_names or slug in entry_names):
            print(f"Skipping {slug}: the name is already used by an unmanaged entry.", file=sys.stderr)
            continue
        route = deployment(model)
        entry = catalog_entry(model, priority)
        if slug in route_names:
            routes[route_names.index(slug)] = route
        else:
            routes.append(route)
            route_names.append(slug)
        if slug in entry_names:
            entries[entry_names.index(slug)] = entry
        else:
            entries.append(entry)
            entry_names.append(slug)
        managed.add(slug)
        current.add(slug)
    for entry in entries:
        if entry.get("slug") in managed and entry.get("slug") not in current:
            entry["visibility"] = "hide"
    if not current:
        raise ValueError("No Copilot models could be added without name conflicts.")
    return config, catalog, {"models": sorted(managed)}


def tool_call_repair_source() -> Path:
    return Path(__file__).resolve().with_name(TOOL_CALL_REPAIR_MODULE)


def tool_call_repair_file() -> Path:
    return CONFIG_FILE.parent / TOOL_CALL_REPAIR_MODULE


def speed_monitor_source() -> Path:
    return Path(__file__).resolve().with_name(SPEED_MONITOR_MODULE)


def speed_monitor_file() -> Path:
    return CONFIG_FILE.parent / SPEED_MONITOR_MODULE


def ensure_callback(config: dict, callback: str) -> None:
    settings = config.get("litellm_settings")
    if settings is None:
        settings = {}
        config["litellm_settings"] = settings
    if not isinstance(settings, dict):
        raise ValueError("Invalid [litellm_settings] in gateway config.")
    callbacks = settings.get("callbacks")
    if callbacks is None:
        settings["callbacks"] = [callback]
    elif isinstance(callbacks, str):
        if callbacks != callback:
            settings["callbacks"] = [callbacks, callback]
    elif isinstance(callbacks, list):
        if callback not in callbacks:
            callbacks.append(callback)
    else:
        raise ValueError("Invalid litellm_settings.callbacks in gateway config.")


def enable_tool_call_repair(config: dict) -> None:
    ensure_callback(config, TOOL_CALL_REPAIR_CALLBACK)


def enable_speed_monitor(config: dict) -> None:
    ensure_callback(config, SPEED_MONITOR_CALLBACK)


def linux_client_busy() -> bool:
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal() or int(proc.name) == os.getpid():
            continue
        try:
            stat = (proc / "stat").read_text()
            if stat.rsplit(")", 1)[1].split()[0] == "Z":
                continue
            command = (proc / "cmdline").read_bytes().split(b"\0")
            name = Path(os.fsdecode(command[0])).name if command and command[0] else ""
            if name in {"ChatGPT", "codex"} or b"/usr/lib/chatgpt/" in b" ".join(command):
                return True
        except (FileNotFoundError, ProcessLookupError, PermissionError, IndexError):
            continue
    for path in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
        for line in path.read_text().splitlines()[1:]:
            fields = line.split()
            if fields[3] == "01" and (fields[1].endswith(f":{PORT:04X}") or fields[2].endswith(f":{PORT:04X}")):
                return True
    return False


def macos_process_busy(lines: list[str]) -> bool:
    for line in lines:
        fields = line.strip().split(None, 2)
        if len(fields) < 3:
            continue
        pid, stat, command = fields
        if not pid.isdecimal() or int(pid) == os.getpid() or stat.startswith("Z"):
            continue
        executable = Path(command.split(None, 1)[0]).name
        if executable in {"ChatGPT", "codex"} or any(
            marker in command for marker in ("/ChatGPT.app/", "/Codex.app/", "/usr/lib/chatgpt/")
        ):
            return True
    return False


def macos_client_busy() -> bool:
    result = subprocess.run(
        ["/bin/ps", "-ww", "-axo", "pid=,stat=,args="],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0 and macos_process_busy(result.stdout.splitlines()):
        return True
    lsof = "/usr/sbin/lsof" if Path("/usr/sbin/lsof").exists() else "lsof"
    try:
        result = subprocess.run(
            [lsof, "-nP", f"-iTCP:{PORT}", "-sTCP:ESTABLISHED", "-t"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    return bool(result.stdout.strip())


def client_busy() -> bool:
    if IS_MACOS:
        return macos_client_busy()
    return linux_client_busy()


def systemctl(*args: str) -> None:
    subprocess.run(["systemctl", "--user", *args], check=True)


def launchctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, check=False)


def gateway_active() -> bool:
    if IS_MACOS:
        return launchctl("print", f"gui/{os.getuid()}/{GATEWAY_LABEL}").returncode == 0
    return subprocess.run(
        ["systemctl", "--user", "is-active", "--quiet", "copilot-chatgpt.service"],
        check=False,
    ).returncode == 0


def restart_gateway(active: bool) -> None:
    if IS_MACOS:
        if not active:
            return
        target = f"gui/{os.getuid()}/{GATEWAY_LABEL}"
        result = launchctl("kickstart", "-k", target)
        if result.returncode:
            raise subprocess.CalledProcessError(result.returncode, ["launchctl", "kickstart", "-k", target], result.stderr)
    else:
        systemctl("try-restart", "copilot-chatgpt.service")


def start_gateway() -> None:
    if IS_MACOS:
        target = f"gui/{os.getuid()}/{GATEWAY_LABEL}"
        if launchctl("print", target).returncode == 0:
            result = launchctl("kickstart", "-k", target)
        else:
            if not LAUNCH_GATEWAY.exists():
                raise RuntimeError("Gateway LaunchAgent is not installed; run setup first.")
            result = launchctl("bootstrap", f"gui/{os.getuid()}", str(LAUNCH_GATEWAY))
        if result.returncode:
            raise RuntimeError(f"launchctl failed: {result.stderr.strip()}")
    else:
        if not SERVICE_FILE.exists():
            raise RuntimeError("Gateway systemd service is not installed; run setup first.")
        systemctl("start", "copilot-chatgpt.service")


def stop_gateway() -> None:
    if IS_MACOS:
        target = f"gui/{os.getuid()}/{GATEWAY_LABEL}"
        if launchctl("print", target).returncode == 0:
            result = launchctl("bootout", target)
            if result.returncode:
                raise RuntimeError(f"launchctl failed: {result.stderr.strip()}")
    else:
        systemctl("stop", "copilot-chatgpt.service")


def restart_gateway_service() -> None:
    if IS_MACOS:
        target = f"gui/{os.getuid()}/{GATEWAY_LABEL}"
        if launchctl("print", target).returncode == 0:
            result = launchctl("kickstart", "-k", target)
            if result.returncode:
                raise RuntimeError(f"launchctl failed: {result.stderr.strip()}")
        else:
            start_gateway()
    else:
        if not SERVICE_FILE.exists():
            raise RuntimeError("Gateway systemd service is not installed; run setup first.")
        systemctl("restart", "copilot-chatgpt.service")


def wait_ready() -> None:
    key = next(
        (line.partition("=")[2] for line in ENV_FILE.read_text(encoding="utf-8").splitlines()
         if line.startswith("LITELLM_MASTER_KEY=")),
        "",
    )
    if not key:
        raise ValueError("Gateway master key is missing.")
    request = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/v1/models", headers={"Authorization": "Bearer " + key}
    )
    deadline = time.monotonic() + 40
    while True:
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect).open(request, timeout=2) as response:
                data = json.load(response)
            if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                raise ValueError("Gateway returned an invalid model list.")
            return
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if time.monotonic() >= deadline:
                raise RuntimeError("Gateway did not become ready after restart.") from None
            time.sleep(1)


def sync_locked() -> bool:
    models = fetch_models()
    if client_busy():
        print("Client or gateway connection is active; update deferred until idle.")
        return False
    provider_models = discover_provider_models()
    config = yaml.safe_load(CONFIG_FILE.read_text(encoding="utf-8"))
    catalog = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    state = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}
    config, catalog, state = merge(config, catalog, state, models)
    ensure_deepseek_models(config, catalog, provider_models.get("deepseek"))
    ensure_token_plan_models(config, catalog, provider_models.get("token_plan"))
    enable_tool_call_repair(config)
    enable_speed_monitor(config)
    outputs = {
        CONFIG_FILE: yaml.safe_dump(config, allow_unicode=True, sort_keys=False),
        tool_call_repair_file(): tool_call_repair_source().read_text(encoding="utf-8"),
        speed_monitor_file(): speed_monitor_source().read_text(encoding="utf-8"),
        CATALOG_FILE: json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
        STATE_FILE: json.dumps(state, ensure_ascii=False, indent=2) + "\n",
    }
    if all(path.exists() and path.read_text(encoding="utf-8") == text for path, text in outputs.items()):
        print("Model catalog is already up to date.")
        return True
    previous = {path: path.read_text(encoding="utf-8") if path.exists() else None for path in outputs}
    restart_attempted = False
    active = gateway_active()
    try:
        for path, text in outputs.items():
            atomic_write(path, text)
        if client_busy():
            raise RuntimeError("A client started during synchronization; rolling back.")
        restart_attempted = True
        restart_gateway(active)
        if active:
            wait_ready()
    except Exception as error:
        for path, text in previous.items():
            if text is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, text)
        if restart_attempted:
            try:
                restart_gateway(active)
                if active:
                    wait_ready()
            except (subprocess.CalledProcessError, RuntimeError, ValueError, OSError) as rollback_error:
                raise RuntimeError(f"Synchronization failed and gateway restart failed after rollback: {rollback_error}") from error
        raise
    if provider_models.get("deepseek") is not None:
        print(f"Synchronized {len(provider_models['deepseek'])} DeepSeek model routes.")
    if provider_models.get("token_plan") is not None:
        print(f"Synchronized {len(provider_models['token_plan'])} Token Plan model routes.")
    print(f"Synchronized {len(state['models'])} Copilot model routes. Restart the client to load the catalog.")
    return True


def ensure_codex_plugin_config(marketplace: Path) -> None:
    """Register installed local plugins in config.toml without changing other Codex settings."""
    config_path = CODEX / "config.toml"
    if not marketplace.exists() or not config_path.exists():
        return
    doc = tomlkit.parse(config_path.read_text(encoding="utf-8"))
    changed = False
    marketplaces = doc.get("marketplaces")
    if not isinstance(marketplaces, dict):
        marketplaces = tomlkit.table()
        doc["marketplaces"] = marketplaces
        changed = True
    marketplace_table = marketplaces.get(PLUGIN_MARKETPLACE)
    if not isinstance(marketplace_table, dict):
        marketplace_table = tomlkit.table()
        marketplaces[PLUGIN_MARKETPLACE] = marketplace_table
        changed = True
    if marketplace_table.get("source_type") != "local":
        marketplace_table["source_type"] = "local"
        changed = True
    if marketplace_table.get("source") != str(marketplace):
        marketplace_table["source"] = str(marketplace)
        changed = True
    plugins = doc.get("plugins")
    if not isinstance(plugins, dict):
        plugins = tomlkit.table()
        doc["plugins"] = plugins
        changed = True
    for name in (PLUGIN_NAME,):
        key = f"{name}@{PLUGIN_MARKETPLACE}"
        plugin_table = plugins.get(key)
        if not isinstance(plugin_table, dict):
            plugin_table = tomlkit.table()
            plugins[key] = plugin_table
            changed = True
        if plugin_table.get("enabled") is not True:
            plugin_table["enabled"] = True
            changed = True
    for retired in ("copilot-usage", "token-plan-media"):
        key = f"{retired}@{PLUGIN_MARKETPLACE}"
        if key in plugins:
            del plugins[key]
            changed = True
    tui = doc.get("tui")
    if isinstance(tui, dict):
        provider = tui.get("status_line_provider")
        if isinstance(provider, dict) and provider.get("server") in {"copilot_usage", "token_plan_media"}:
            provider["server"] = "codex_bridge"
            changed = True
    if changed:
        atomic_write(config_path, tomlkit.dumps(doc))


def sync() -> bool:
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (CONFIG / "sync.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if client_busy():
            print("Client or gateway connection is active; update deferred until idle.")
            return False
        fingerprint_file = CONFIG / "codex-plugin.sha256"
        executable = str(Path(sys.executable).absolute())
        marketplace = CONFIG / "codex-plugin"
        source = Path(__file__).resolve().parent / "codex-plugin"
        if plugins_need_refresh(source, marketplace, fingerprint_file):
            marketplace = install_codex_plugin(executable)
            ensure_codex_plugin_config(marketplace)
            atomic_write(fingerprint_file, _plugin_fingerprint(source) + "\n")
        else:
            ensure_codex_plugin_config(marketplace)
        result = sync_locked()
        return result


def quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)


def shell_command(argv: list[str]) -> str:
    return " ".join(shlex.quote(arg) for arg in argv)


def gateway_launcher() -> Path:
    return Path(__file__).resolve().parent / "gateway_launcher.py"


def shell_proxy_script() -> Path:
    return CONFIG / "shell-proxy.sh"


def read_managed_shell_proxy() -> dict[str, str]:
    try:
        data = json.loads((CONFIG / "codex-proxy-env.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    allowed = (*system_proxy.PROXY_KEYS, SHELL_PROXY_MARKER)
    return {
        key: value
        for key, value in data.items()
        if key in allowed and isinstance(value, str)
    }


def sync_codex_shell_proxy(doc, detected: dict[str, str]) -> dict[str, str]:
    """Expose the system proxy to shells spawned by Codex without clobbering user overrides."""
    previous = read_managed_shell_proxy()
    policy = doc.get("shell_environment_policy")
    if policy is None:
        if not detected and not previous:
            return {}
        policy = tomlkit.table()
        doc["shell_environment_policy"] = policy
    if not hasattr(policy, "get"):
        raise ValueError("Invalid [shell_environment_policy] in Codex config.")
    env_table = policy.get("set")
    if env_table is None:
        if not detected and not previous:
            return {}
        env_table = tomlkit.table()
        policy["set"] = env_table
    if not hasattr(env_table, "get"):
        raise ValueError("Invalid [shell_environment_policy.set] in Codex config.")

    managed: dict[str, str] = {}
    for key in system_proxy.PROXY_KEYS:
        existing = env_table.get(key)
        current = str(existing) if existing is not None else None
        previous_value = previous.get(key)
        other_case = any(str(name) != key and str(name).lower() == key for name in env_table)
        if key in detected and not other_case:
            if current is None or current == previous_value or current == detected[key]:
                env_table[key] = detected[key]
                managed[key] = detected[key]
        elif current is not None and previous_value is not None and current == previous_value:
            del env_table[key]

    existing_marker = env_table.get(SHELL_PROXY_MARKER)
    current_marker = str(existing_marker) if existing_marker is not None else None
    previous_marker = previous.get(SHELL_PROXY_MARKER)
    if managed:
        if current_marker is None or current_marker == previous_marker or current_marker == "1":
            env_table[SHELL_PROXY_MARKER] = "1"
            managed[SHELL_PROXY_MARKER] = "1"
    elif current_marker is not None and previous_marker is not None and current_marker == previous_marker:
        del env_table[SHELL_PROXY_MARKER]

    if len(env_table) == 0:
        del policy["set"]
    if len(policy) == 0:
        del doc["shell_environment_policy"]
    state_file = CONFIG / "codex-proxy-env.json"
    if managed:
        atomic_write(state_file, json.dumps(managed, ensure_ascii=False, indent=2) + "\n")
    else:
        state_file.unlink(missing_ok=True)
    return managed


def render_shell_proxy_script(executable: str, helper: Path) -> str:
    python = shlex.quote(executable)
    module = shlex.quote(str(helper))
    return f"""# Managed by codex-copilot-deepseek. Refreshes system proxy settings for new shells.
if [ "${{{SHELL_PROXY_MARKER}:-}}" = "1" ]; then
    unset http_proxy https_proxy all_proxy no_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY
fi
if [ -z "${{http_proxy:-}}" ] && [ -z "${{HTTP_PROXY:-}}" ] && [ -z "${{https_proxy:-}}" ] && [ -z "${{HTTPS_PROXY:-}}" ] && [ -z "${{all_proxy:-}}" ] && [ -z "${{ALL_PROXY:-}}" ]; then
    __codex_bridge_proxy="$({python} {module} --shell 2>/dev/null)" || __codex_bridge_proxy=""
    if [ -n "$__codex_bridge_proxy" ]; then
        eval "$__codex_bridge_proxy"
    fi
    unset __codex_bridge_proxy
fi
"""


def _shell_hook_targets(home: Path) -> list[Path]:
    targets = [home / ".zshenv"]
    if not IS_MACOS and os.path.basename(os.environ.get("SHELL", "")) in {"bash", "sh"}:
        targets.append(home / ".bashrc")
        login = home / ".bash_profile" if (home / ".bash_profile").exists() else home / ".profile"
        targets.append(login)
    return list(dict.fromkeys(targets))


def install_shell_proxy_hook() -> list[Path]:
    """Install a zsh (and Linux bash) startup hook so Codex shells inherit the system proxy."""
    helper = Path(__file__).resolve().parent / "system_proxy.py"
    script_path = shell_proxy_script()
    executable = str(Path(sys.executable).absolute())
    atomic_write(script_path, render_shell_proxy_script(executable, helper), 0o600)
    quoted = shlex.quote(str(script_path))
    block = f"{SHELL_HOOK_START}\n[ -r {quoted} ] && . {quoted}\n{SHELL_HOOK_END}"
    pattern = re.compile(re.escape(SHELL_HOOK_START) + r".*?" + re.escape(SHELL_HOOK_END), re.S)
    backup_dir = CONFIG / "backups"
    updated: list[Path] = []
    for target in _shell_hook_targets(HOME):
        existing = target.read_text(encoding="utf-8") if target.exists() else ""
        if pattern.search(existing):
            content = pattern.sub(lambda _: block, existing, count=1)
        else:
            if existing:
                backup = backup_dir / f"{target.name}.before-bridge"
                if not backup.exists():
                    atomic_write(backup, existing)
                content = existing.rstrip("\n") + "\n\n" + block + "\n"
            else:
                content = block + "\n"
        mode = target.stat().st_mode & 0o777 if target.exists() else 0o644
        atomic_write(target, content, mode)
        updated.append(target)
    return updated


def sync_gateway_service_proxy() -> dict[str, str]:
    """Keep a proxy block in service.env so old and new launch commands both use the system proxy."""
    settings = system_proxy.detect_proxy()
    if not ENV_FILE.exists():
        return settings
    existing = ENV_FILE.read_text(encoding="utf-8")
    pattern = re.compile(re.escape(GATEWAY_PROXY_START) + r".*?" + re.escape(GATEWAY_PROXY_END), re.S)
    base = pattern.sub("", existing).rstrip("\n")
    if settings:
        lines = [GATEWAY_PROXY_START, f"{system_proxy.MANAGED_SERVICE_MARKER}=1"]
        lines.extend(f"{key}={settings[key]}" for key in system_proxy.PROXY_KEYS if key in settings)
        lines.append(GATEWAY_PROXY_END)
        block = "\n".join(lines)
        content = (base + "\n\n" if base else "") + block + "\n"
    else:
        content = base + "\n" if base else ""
    if content != existing:
        atomic_write(ENV_FILE, content, 0o600)
    return settings


def launchd_gateway(executable: str) -> dict:
    gateway_args = [
        executable, str(gateway_launcher()),
        "--config", str(CONFIG_FILE), "--host", "127.0.0.1", "--port", str(PORT),
    ]
    command = (
        f"set -a; . {shlex.quote(str(ENV_FILE))}; . {shlex.quote(str(DEEPSEEK_ENV))}; "
        f". {shlex.quote(str(TOKEN_PLAN_ENV))}; set +a; "
        f"export GITHUB_COPILOT_TOKEN_DIR={shlex.quote(str(TOKEN_FILE.parent))}; "
        f"exec {shell_command(gateway_args)}"
    )
    return {
        "Label": GATEWAY_LABEL,
        "ProgramArguments": ["/bin/sh", "-c", command],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 5,
        "StandardOutPath": str(LOG_DIR / "gateway.log"),
        "StandardErrorPath": str(LOG_DIR / "gateway.err.log"),
    }


def launchd_sync(executable: str, script: str) -> dict:
    return {
        "Label": SYNC_LABEL,
        "ProgramArguments": [executable, script, "sync"],
        "EnvironmentVariables": {
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            "LITELLM_TELEMETRY": "False",
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        },
        "StartInterval": 300,
        "StandardOutPath": str(LOG_DIR / "sync.log"),
        "StandardErrorPath": str(LOG_DIR / "sync.err.log"),
    }


def launchd_usage(executable: str) -> dict:
    script = Path(__file__).resolve().parent / "usage_server.py"
    return {
        "Label": USAGE_LABEL,
        "ProgramArguments": [executable, "-u", str(script), "--port", str(USAGE_PORT)],
        "EnvironmentVariables": {
            "PYTHONUNBUFFERED": "1",
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        },
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 5,
        "StandardOutPath": str(LOG_DIR / "usage.log"),
        "StandardErrorPath": str(LOG_DIR / "usage.err.log"),
    }


def install_codex_plugin(executable: str) -> Path:
    source = Path(__file__).resolve().parent / "codex-plugin"
    marketplace = CONFIG / "codex-plugin"
    marketplace.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    shutil.copytree(source, marketplace, dirs_exist_ok=True)
    for retired in ("copilot-usage", "token-plan-media"):
        stale_plugin = marketplace / "plugins" / retired
        if stale_plugin.exists():
            shutil.rmtree(stale_plugin)
    plugin_servers = (
        (PLUGIN_NAME, "codex_bridge", "codex_bridge_plugin.py", 600),
    )
    cache_root = CODEX / "plugins" / "cache" / PLUGIN_MARKETPLACE
    for plugin, server_name, script_name, timeout in plugin_servers:
        plugin_dir = marketplace / "plugins" / plugin
        server = {
            "command": executable,
            "args": ["-u", str(Path(__file__).resolve().parent / script_name)],
            "cwd": ".",
            "env_vars": ["HOME", "CODEX_HOME"],
        }
        if timeout is not None:
            server["tool_timeout_sec"] = timeout
        mcp = {"mcpServers": {server_name: server}}
        atomic_write(plugin_dir / ".mcp.json", json.dumps(mcp, indent=2) + "\n", 0o644)
        cache = cache_root / plugin / PLUGIN_VERSION
        if cache.exists():
            shutil.rmtree(cache)
        shutil.copytree(plugin_dir, cache)
    for retired in ("copilot-usage", "token-plan-media"):
        stale_cache = cache_root / retired
        if stale_cache.exists():
            shutil.rmtree(stale_cache)
    return marketplace


def _plugin_fingerprint(marketplace: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(marketplace.rglob("*")):
        if not path.is_file():
            continue
        digest.update(str(path.relative_to(marketplace)).encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def plugins_need_refresh(source: Path, marketplace: Path, marker: Path) -> bool:
    if not marketplace.exists():
        return True
    source_fingerprint = _plugin_fingerprint(source)
    if _plugin_fingerprint(marketplace) != source_fingerprint:
        return True
    try:
        previous = marker.read_text(encoding="utf-8").strip()
    except OSError:
        return True
    return previous != source_fingerprint


def validate_services(files: dict[Path, str]) -> None:
    if IS_MACOS:
        result = subprocess.run(
            ["plutil", "-lint", *map(str, files)],
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode or result.stderr.strip():
            raise RuntimeError(f"Invalid launchd property list: {result.stderr.strip() or result.stdout.strip()}")
    else:
        result = subprocess.run(
            ["systemd-analyze", "--user", "verify", *map(str, files)],
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode or result.stderr.strip():
            raise RuntimeError(f"Invalid systemd unit: {result.stderr.strip()}")


def load_services() -> None:
    if IS_MACOS:
        uid = os.getuid()
        for label, path in (
            (GATEWAY_LABEL, LAUNCH_GATEWAY),
            (SYNC_LABEL, LAUNCH_SYNC),
            (USAGE_LABEL, LAUNCH_USAGE),
        ):
            launchctl("bootout", f"gui/{uid}/{label}")
            result = launchctl("bootstrap", f"gui/{uid}", str(path))
            if result.returncode:
                raise RuntimeError(f"launchctl bootstrap failed for {path}: {result.stderr.strip()}")
    else:
        systemctl(
            "enable",
            "--now",
            "copilot-chatgpt.service",
            "copilot-chatgpt-sync.timer",
            "copilot-chatgpt-usage.service",
        )


def setup() -> None:
    if client_busy():
        raise RuntimeError("Close ChatGPT/Codex and finish gateway requests before setup.")
    if not TOKEN_FILE.exists():
        raise RuntimeError("Run 'python bridge.py login' to authorize GitHub Copilot first.")
    CODEX.mkdir(mode=0o700, parents=True, exist_ok=True)
    config_path = CODEX / "config.toml"
    original = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    backup = CODEX / "backup-copilot-chatgpt"
    backup.mkdir(mode=0o700, exist_ok=True)
    if config_path.exists() and not (backup / "config-before-bridge.toml").exists():
        atomic_write(backup / "config-before-bridge.toml", original)
    if CATALOG_FILE.exists() and not (backup / "models-before-bridge.json").exists():
        atomic_write(backup / "models-before-bridge.json", CATALOG_FILE.read_text(encoding="utf-8"))
    ensure_codex_catalog()
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(CONFIG, 0o700)
    atomic_write(tool_call_repair_file(), tool_call_repair_source().read_text(encoding="utf-8"))
    atomic_write(speed_monitor_file(), speed_monitor_source().read_text(encoding="utf-8"))
    TOKEN_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(TOKEN_FILE.parent, 0o700)
    os.chmod(TOKEN_FILE, 0o600)
    eligible_models(fetch_models())
    if not ENV_FILE.exists():
        atomic_write(ENV_FILE, "LITELLM_MASTER_KEY=sk-" + secrets.token_urlsafe(32) + "\nLITELLM_LOCAL_MODEL_COST_MAP=True\nLITELLM_TELEMETRY=False\n")
    key = ""
    if DEEPSEEK_ENV.exists():
        key = next(
            (line.partition("=")[2].strip() for line in DEEPSEEK_ENV.read_text(encoding="utf-8").splitlines()
             if line.startswith("API_GPT_DEEPSEEK=")),
            "",
        )
    if not key:
        key = getpass.getpass("DeepSeek API key: ").strip()
        if not key or any(c in key for c in "\r\n"):
            raise ValueError("A nonempty single-line DeepSeek API key is required.")
        atomic_write(DEEPSEEK_ENV, "API_GPT_DEEPSEEK=" + key + "\n")
    existing_token_plan_key = read_env_value(TOKEN_PLAN_ENV, TOKEN_PLAN_KEY_ENV)
    token_plan_key = existing_token_plan_key
    if not token_plan_key and sys.stdin.isatty():
        token_plan_key = getpass.getpass("Token Plan API key (personal, sk-sp-..., leave blank to skip): ").strip()
    if token_plan_key and not valid_token_plan_key(token_plan_key):
        raise ValueError("A single-line Token Plan personal API key starting with sk-sp- is required.")
    if not TOKEN_PLAN_ENV.exists() or token_plan_key != existing_token_plan_key:
        write_env_value(TOKEN_PLAN_ENV, TOKEN_PLAN_KEY_ENV, token_plan_key)
    for path in (ENV_FILE, DEEPSEEK_ENV, TOKEN_PLAN_ENV):
        os.chmod(path, 0o600)
    if not CONFIG_FILE.exists():
        routes = []
        for slug in DEEPSEEK_MODELS:
            routes.append(deepseek_route(slug))
        for slug in TOKEN_PLAN_MODELS:
            routes.append(token_plan_route(slug))
        atomic_write(CONFIG_FILE, yaml.safe_dump({"model_list": routes, "general_settings": {"master_key": "os.environ/LITELLM_MASTER_KEY"}, "litellm_settings": {"telemetry": False, "callbacks": [TOOL_CALL_REPAIR_CALLBACK, SPEED_MONITOR_CALLBACK]}}, sort_keys=False))
    doc = tomlkit.parse(original)
    doc["model_provider"] = "local_router"
    token_plan_slugs = {TOKEN_PLAN_MODEL_PREFIX + slug for slug in TOKEN_PLAN_MODELS}
    if doc.get("model") not in DEEPSEEK_MODELS and doc.get("model") not in token_plan_slugs:
        doc["model"] = "deepseek-flash"
    doc["model_catalog_json"] = str(CATALOG_FILE)
    features = doc.setdefault("features", tomlkit.table())
    features["respect_system_proxy"] = True
    features["enable_mcp_apps"] = True
    sync_codex_shell_proxy(doc, system_proxy.detect_proxy())
    doc["suppress_unstable_features_warning"] = True
    executable = str(Path(sys.executable).absolute())
    launcher = str(gateway_launcher())
    script = str(Path(__file__).resolve())
    usage_server_script = str(Path(__file__).resolve().parent / "usage_server.py")
    install_shell_proxy_hook()
    sync_gateway_service_proxy()
    marketplace = install_codex_plugin(executable)
    atomic_write(CONFIG / "codex-plugin.sha256", _plugin_fingerprint(Path(__file__).resolve().parent / "codex-plugin") + "\n")
    marketplaces = doc.setdefault("marketplaces", tomlkit.table())
    marketplace_table = tomlkit.table()
    marketplace_table["source_type"] = "local"
    marketplace_table["source"] = str(marketplace)
    marketplaces[PLUGIN_MARKETPLACE] = marketplace_table
    plugins = doc.setdefault("plugins", tomlkit.table())
    plugin_table = tomlkit.table()
    plugin_table["enabled"] = True
    plugins[f"{PLUGIN_NAME}@{PLUGIN_MARKETPLACE}"] = plugin_table
    for retired in ("copilot-usage", "token-plan-media"):
        plugins.pop(f"{retired}@{PLUGIN_MARKETPLACE}", None)
    servers = doc.get("mcp_servers")
    if servers is not None and "copilot_usage" in servers:
        del servers["copilot_usage"]
        if len(servers) == 0:
            del doc["mcp_servers"]
    tui = doc.setdefault("tui", tomlkit.table())
    statusline_provider = tomlkit.inline_table()
    statusline_provider.update({"server": "codex_bridge", "tool": "usage_status"})
    tui["status_line_provider"] = statusline_provider
    providers = doc.setdefault("model_providers", tomlkit.table())
    provider = tomlkit.table()
    provider.update({"name": "DeepSeek, Token Plan and GitHub Copilot", "base_url": f"http://127.0.0.1:{PORT}/v1", "wire_api": "responses"})
    provider["auth"] = {"command": "/usr/bin/sed", "args": ["-n", "s/^LITELLM_MASTER_KEY=//p", str(ENV_FILE)]}
    providers["local_router"] = provider
    unit = f"""[Unit]
Description=Local GitHub Copilot gateway for Codex
After=network-online.target

[Service]
Type=simple
EnvironmentFile=%h/.config/copilot-chatgpt/service.env
EnvironmentFile=%h/.config/copilot-chatgpt/deepseek.env
EnvironmentFile=-%h/.config/copilot-chatgpt/token-plan.env
Environment=GITHUB_COPILOT_TOKEN_DIR={quoted(str(TOKEN_FILE.parent))}
ExecStart={quoted(executable)} {quoted(launcher)} --config {quoted(str(CONFIG_FILE))} --host 127.0.0.1 --port {PORT}
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=default.target
"""
    sync_unit = f"""[Unit]
Description=Synchronize Copilot models for Codex
After=network-online.target

[Service]
Type=oneshot
Environment=LITELLM_LOCAL_MODEL_COST_MAP=True
Environment=LITELLM_TELEMETRY=False
ExecStart={quoted(executable)} {quoted(script)} sync
"""
    usage_unit = f"""[Unit]
Description=Local usage dashboard for the Codex bridge
After=network-online.target

[Service]
Type=simple
ExecStart={quoted(executable)} -u {quoted(usage_server_script)} --port {USAGE_PORT}
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=default.target
"""
    timer = """[Unit]
Description=Refresh Copilot models for Codex

[Timer]
OnBootSec=1min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
"""
    if IS_MACOS:
        LOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        units = {
            LAUNCH_GATEWAY: plistlib.dumps(launchd_gateway(executable)).decode("utf-8"),
            LAUNCH_SYNC: plistlib.dumps(launchd_sync(executable, script)).decode("utf-8"),
            LAUNCH_USAGE: plistlib.dumps(launchd_usage(executable)).decode("utf-8"),
        }
    else:
        units = {SERVICE_FILE: unit, SYNC_SERVICE: sync_unit, TIMER_FILE: timer, USAGE_SERVICE: usage_unit}
    old_units = {path: path.read_text(encoding="utf-8") if path.exists() else None for path in units}
    try:
        for path, content in units.items():
            atomic_write(path, content, 0o644)
        validate_services(units)
    except Exception:
        for path, content in old_units.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, content, 0o644)
        raise
    if not IS_MACOS:
        systemctl("daemon-reload")
    if not sync():
        raise RuntimeError("A client became active during setup; retry when it is closed.")
    load_services()
    wait_ready()
    atomic_write(config_path, tomlkit.dumps(doc))
    print("Setup complete. Start or restart ChatGPT/Codex to load the catalog.")


def login() -> None:
    system_proxy.apply_to_environ()
    TOKEN_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(TOKEN_FILE.parent, 0o700)
    os.environ["GITHUB_COPILOT_TOKEN_DIR"] = str(TOKEN_FILE.parent)
    from litellm.llms.github_copilot.authenticator import Authenticator

    old_umask = os.umask(0o077)
    try:
        Authenticator().get_access_token()
    finally:
        os.umask(old_umask)
    os.chmod(TOKEN_FILE, 0o600)
    print("GitHub Copilot authorization saved.")


def start() -> None:
    sync_gateway_service_proxy()
    start_gateway()
    wait_ready()
    print("Gateway started.")


def stop() -> None:
    stop_gateway()
    print("Gateway stopped.")


def restart() -> None:
    sync_gateway_service_proxy()
    restart_gateway_service()
    wait_ready()
    print("Gateway restarted.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("login", "setup", "sync", "start", "stop", "restart"))
    args = parser.parse_args()
    try:
        {"login": login, "setup": setup, "sync": sync, "start": start, "stop": stop, "restart": restart}[args.command]()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
