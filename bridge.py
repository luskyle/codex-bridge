#!/usr/bin/env python3
"""Maintain a local LiteLLM bridge and a Codex model catalog."""

from __future__ import annotations

import argparse
import copy
import fcntl
import getpass
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
os.environ["LITELLM_TELEMETRY"] = "False"

import tomlkit
import yaml
from litellm.llms.github_copilot.common_utils import get_copilot_default_headers
from litellm.proxy.common_utils.codex_model_catalog import codex_base_instructions
from litellm.proxy.common_utils.codex_model_translation import CodexCapabilities, codex_fallback_entry

HOME = Path.home()
CONFIG = HOME / ".config" / "copilot-chatgpt"
CODEX = HOME / ".codex"
CONFIG_FILE = CONFIG / "config.yaml"
CATALOG_FILE = CODEX / "models.json"
STATE_FILE = CONFIG / "managed-models.json"
SERVICE_FILE = HOME / ".config/systemd/user/copilot-chatgpt.service"
SYNC_SERVICE = HOME / ".config/systemd/user/copilot-chatgpt-sync.service"
TIMER_FILE = HOME / ".config/systemd/user/copilot-chatgpt-sync.timer"
TOKEN_FILE = CONFIG / "github-token/access-token"
ENV_FILE = CONFIG / "service.env"
DEEPSEEK_ENV = CONFIG / "deepseek.env"
PORT = 41437
MODEL_URL = "https://api.githubcopilot.com/models"
EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max"}
CODEX_INCOMPATIBLE = {
    "grok-4.7": "rejects tool formats sent by Codex 0.178.0-alpha.5",
}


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


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "Unexpected redirect", headers, fp)


def fetch_models() -> list[dict]:
    token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    if not token:
        raise ValueError("The GitHub Copilot token file is empty; run login.")
    request = urllib.request.Request(MODEL_URL, headers=get_copilot_default_headers(token))
    with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as response:
        body = response.read(4 * 1024 * 1024 + 1)
    if len(body) > 4 * 1024 * 1024:
        raise ValueError("Copilot model response is unexpectedly large.")
    result = json.loads(body)
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise ValueError("Copilot returned an invalid model list.")
    return result["data"]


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


def client_busy() -> bool:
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


def systemctl(*args: str) -> None:
    subprocess.run(["systemctl", "--user", *args], check=True)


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
    config = yaml.safe_load(CONFIG_FILE.read_text(encoding="utf-8"))
    catalog = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    state = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}
    config, catalog, state = merge(config, catalog, state, models)
    outputs = {
        CONFIG_FILE: yaml.safe_dump(config, allow_unicode=True, sort_keys=False),
        CATALOG_FILE: json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
        STATE_FILE: json.dumps(state, ensure_ascii=False, indent=2) + "\n",
    }
    if all(path.exists() and path.read_text(encoding="utf-8") == text for path, text in outputs.items()):
        print("Model catalog is already up to date.")
        return True
    previous = {path: path.read_text(encoding="utf-8") if path.exists() else None for path in outputs}
    restart_attempted = False
    active = subprocess.run(
        ["systemctl", "--user", "is-active", "--quiet", "copilot-chatgpt.service"],
        check=False,
    ).returncode == 0
    try:
        for path, text in outputs.items():
            atomic_write(path, text)
        if client_busy():
            raise RuntimeError("A client started during synchronization; rolling back.")
        restart_attempted = True
        systemctl("try-restart", "copilot-chatgpt.service")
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
                systemctl("try-restart", "copilot-chatgpt.service")
                if active:
                    wait_ready()
            except (subprocess.CalledProcessError, RuntimeError, ValueError, OSError) as rollback_error:
                raise RuntimeError(f"Synchronization failed and gateway restart failed after rollback: {rollback_error}") from error
        raise
    print(f"Synchronized {len(state['models'])} Copilot model routes. Restart the client to load the catalog.")
    return True


def sync() -> bool:
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (CONFIG / "sync.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return sync_locked()


def quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)


def setup() -> None:
    if client_busy():
        raise RuntimeError("Close ChatGPT/Codex and finish gateway requests before setup.")
    if not CATALOG_FILE.exists() or not (CODEX / "config.toml").exists():
        raise RuntimeError("First configure DeepSeek with its official Codex setup instructions.")
    catalog = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    if not {"deepseek-flash", "deepseek-v4-pro"} <= {m.get("slug") for m in catalog.get("models", [])}:
        raise RuntimeError("The DeepSeek model catalog is missing; complete the official setup first.")
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(CONFIG, 0o700)
    TOKEN_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(TOKEN_FILE.parent, 0o700)
    if not TOKEN_FILE.exists():
        raise RuntimeError("Run 'python bridge.py login' to authorize GitHub Copilot first.")
    os.chmod(TOKEN_FILE, 0o600)
    eligible_models(fetch_models())
    if not ENV_FILE.exists():
        atomic_write(ENV_FILE, "LITELLM_MASTER_KEY=sk-" + secrets.token_urlsafe(32) + "\nLITELLM_LOCAL_MODEL_COST_MAP=True\nLITELLM_TELEMETRY=False\n")
    if not DEEPSEEK_ENV.exists():
        key = getpass.getpass("DeepSeek API key: ").strip()
        if not key or any(c in key for c in "\r\n"):
            raise ValueError("A nonempty single-line DeepSeek API key is required.")
        atomic_write(DEEPSEEK_ENV, "API_GPT_DEEPSEEK=" + key + "\n")
    for path in (ENV_FILE, DEEPSEEK_ENV):
        os.chmod(path, 0o600)
    if not CONFIG_FILE.exists():
        routes = []
        for slug in ("deepseek-flash", "deepseek-v4-pro"):
            routes.append({"model_name": slug, "litellm_params": {"model": "openai/" + slug, "api_base": "https://api.deepseek.com", "api_key": "os.environ/API_GPT_DEEPSEEK"}, "model_info": {"mode": "responses", "supported_endpoints": ["/v1/responses"]}})
        atomic_write(CONFIG_FILE, yaml.safe_dump({"model_list": routes, "general_settings": {"master_key": "os.environ/LITELLM_MASTER_KEY"}, "litellm_settings": {"telemetry": False}}, sort_keys=False))
    config_path = CODEX / "config.toml"
    original = config_path.read_text(encoding="utf-8")
    backup = CODEX / "backup-copilot-chatgpt"
    backup.mkdir(mode=0o700, exist_ok=True)
    if not (backup / "config-before-bridge.toml").exists():
        atomic_write(backup / "config-before-bridge.toml", original)
    if not (backup / "models-before-bridge.json").exists():
        atomic_write(backup / "models-before-bridge.json", CATALOG_FILE.read_text(encoding="utf-8"))
    doc = tomlkit.parse(original)
    doc["model_provider"] = "local_router"
    if doc.get("model") not in {"deepseek-flash", "deepseek-v4-pro"}:
        doc["model"] = "deepseek-flash"
    doc["model_catalog_json"] = str(CATALOG_FILE)
    providers = doc.setdefault("model_providers", tomlkit.table())
    provider = tomlkit.table()
    provider.update({"name": "DeepSeek and GitHub Copilot", "base_url": f"http://127.0.0.1:{PORT}/v1", "wire_api": "responses"})
    provider["auth"] = {"command": "/usr/bin/sed", "args": ["-n", "s/^LITELLM_MASTER_KEY=//p", str(ENV_FILE)]}
    providers["local_router"] = provider
    executable = str(Path(sys.executable).absolute())
    gateway = str(Path(executable).parent / "litellm")
    script = str(Path(__file__).resolve())
    unit = f"""[Unit]
Description=Local GitHub Copilot gateway for Codex
After=network-online.target

[Service]
Type=simple
EnvironmentFile=%h/.config/copilot-chatgpt/service.env
EnvironmentFile=%h/.config/copilot-chatgpt/deepseek.env
Environment=GITHUB_COPILOT_TOKEN_DIR={quoted(str(TOKEN_FILE.parent))}
ExecStart={quoted(gateway)} --config {quoted(str(CONFIG_FILE))} --host 127.0.0.1 --port {PORT}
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
    timer = """[Unit]
Description=Refresh Copilot models for Codex

[Timer]
OnBootSec=1min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
"""
    units = {SERVICE_FILE: unit, SYNC_SERVICE: sync_unit, TIMER_FILE: timer}
    old_units = {path: path.read_text(encoding="utf-8") if path.exists() else None for path in units}
    try:
        for path, content in units.items():
            atomic_write(path, content, 0o644)
        result = subprocess.run(
            ["systemd-analyze", "--user", "verify", *map(str, units)],
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode or result.stderr.strip():
            raise RuntimeError(f"Invalid systemd unit: {result.stderr.strip()}")
    except Exception:
        for path, content in old_units.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, content, 0o644)
        raise
    systemctl("daemon-reload")
    if not sync():
        raise RuntimeError("A client became active during setup; retry when it is closed.")
    systemctl("enable", "--now", "copilot-chatgpt.service", "copilot-chatgpt-sync.timer")
    wait_ready()
    atomic_write(config_path, tomlkit.dumps(doc))
    print("Setup complete. Start or restart ChatGPT/Codex to load the catalog.")


def login() -> None:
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("login", "setup", "sync"))
    args = parser.parse_args()
    try:
        {"login": login, "setup": setup, "sync": sync}[args.command]()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
