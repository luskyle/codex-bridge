#!/usr/bin/env python3
"""Resolve proxy settings for processes that did not start in an interactive shell."""

from __future__ import annotations

import ast
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading

LOCAL_BYPASS = ("127.0.0.1", "localhost", "::1")
PROXY_VARIABLES = ("http_proxy", "https_proxy", "all_proxy")
PROXY_KEYS = (*PROXY_VARIABLES, "no_proxy")
MANAGED_SERVICE_MARKER = "CODEX_BRIDGE_MANAGED_SYSTEM_PROXY"

_LOCK = threading.Lock()
_RUNTIME: dict[str, object] = {"original": None, "managed": set()}


def _lookup(environ, key: str) -> str:
    for name in (key, key.upper()):
        value = environ.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _with_scheme(value: str) -> str:
    value = value.strip()
    return value if "://" in value else "http://" + value


def normalize_no_proxy(values) -> str:
    result = list(LOCAL_BYPASS)
    for raw in values:
        if not isinstance(raw, str):
            continue
        value = raw.strip()
        if not value or value.startswith("<"):
            continue
        if value.startswith("*."):
            value = value[1:]
        if value not in result:
            result.append(value)
    return ",".join(result)


def _finish(settings: dict[str, str]) -> dict[str, str]:
    result = {
        key: _with_scheme(settings[key])
        for key in PROXY_VARIABLES
        if isinstance(settings.get(key), str) and settings[key].strip()
    }
    if not result:
        return {}
    no_proxy = settings.get("no_proxy") or ""
    values = no_proxy.split(",") if isinstance(no_proxy, str) else []
    result["no_proxy"] = normalize_no_proxy(values)
    return result


def _explicit(environ) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for key in PROXY_VARIABLES:
        value = _lookup(environ, key)
        if value:
            mapping[key] = _with_scheme(value)
    no_proxy = _lookup(environ, "no_proxy")
    if no_proxy:
        mapping["no_proxy"] = no_proxy
    if "http_proxy" in mapping and "https_proxy" not in mapping and "all_proxy" not in mapping:
        mapping["https_proxy"] = mapping["http_proxy"]
    return mapping


def _host_port(host: str, port: str) -> str:
    host = host.strip()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{host}:{int(port)}"


def parse_macos_proxy(text: str) -> dict[str, str]:
    """Convert `scutil --proxy` output into lowercase proxy environment values."""
    entries: dict[str, str] = {}
    exceptions: list[str] = []
    in_exceptions = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if in_exceptions:
            if line == "}":
                in_exceptions = False
                continue
            match = re.match(r"^\d+\s*:\s*(.*)$", line)
            if match:
                exceptions.append(match.group(1).strip())
            continue
        match = re.match(r"^([A-Za-z][A-Za-z0-9_]*)\s*:\s*(.*)$", line)
        if not match:
            continue
        key, value = match.group(1), match.group(2).strip()
        if key == "ExceptionsList":
            if value.startswith("<array>") and "{}" not in value:
                in_exceptions = True
            continue
        if value.startswith("<"):
            continue
        entries[key] = value

    mapping: dict[str, str] = {}
    for name, env_key in (("HTTP", "http_proxy"), ("HTTPS", "https_proxy")):
        host = entries.get(name + "Proxy", "")
        port = entries.get(name + "Port", "")
        if entries.get(name + "Enable") == "1" and host and port.isdigit() and int(port) > 0:
            mapping[env_key] = "http://" + _host_port(host, port)
    if not mapping and entries.get("SOCKSEnable") == "1":
        host = entries.get("SOCKSProxy", "")
        port = entries.get("SOCKSPort", "")
        if host and port.isdigit() and int(port) > 0:
            mapping["all_proxy"] = "socks5h://" + _host_port(host, port)
    if exceptions:
        mapping["no_proxy"] = ",".join(exceptions)
    return _finish(mapping)


def _run_command(argv: list[str], timeout: float = 3) -> str:
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode != 0 or not isinstance(result.stdout, str):
        return ""
    return result.stdout


def detect_macos_proxy() -> dict[str, str]:
    executable = "/usr/sbin/scutil" if os.path.exists("/usr/sbin/scutil") else shutil.which("scutil")
    if not executable:
        return {}
    output = _run_command([executable, "--proxy"])
    return parse_macos_proxy(output) if output else {}


def _gsettings_get(schema: str, key: str) -> str:
    executable = shutil.which("gsettings")
    if not executable:
        return ""
    return _run_command([executable, "get", schema, key], timeout=1.5).strip()


def _gvariant_string(raw: str) -> str:
    try:
        value = ast.literal_eval(raw.strip())
    except (ValueError, SyntaxError):
        return raw.strip().strip("'").strip('"')
    return value if isinstance(value, str) else ""


def _gvariant_int(raw: str) -> int | None:
    match = re.search(r"-?\d+", raw or "")
    return int(match.group()) if match else None


def _gvariant_strings(raw: str) -> list[str]:
    text = re.sub(r"^@[A-Za-z0-9()]+\s+", "", raw.strip())
    if not text:
        return []
    try:
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return []
    if isinstance(value, str):
        return [value]
    return [item for item in value if isinstance(item, str)] if isinstance(value, (list, tuple)) else []


def detect_linux_proxy() -> dict[str, str]:
    """Read GNOME's manual proxy settings; other desktops rely on proxy env vars."""
    mode = _gvariant_string(_gsettings_get("org.gnome.system.proxy", "mode"))
    if mode != "manual":
        return {}
    mapping: dict[str, str] = {}
    for schema, env_key in (("org.gnome.system.proxy.http", "http_proxy"), ("org.gnome.system.proxy.https", "https_proxy")):
        host = _gvariant_string(_gsettings_get(schema, "host"))
        port = _gvariant_int(_gsettings_get(schema, "port"))
        if host and port:
            mapping[env_key] = "http://" + _host_port(host, str(port))
    if "http_proxy" in mapping and "https_proxy" not in mapping:
        mapping["https_proxy"] = mapping["http_proxy"]
    if not mapping:
        host = _gvariant_string(_gsettings_get("org.gnome.system.proxy.socks", "host"))
        port = _gvariant_int(_gsettings_get("org.gnome.system.proxy.socks", "port"))
        if host and port:
            mapping["all_proxy"] = "socks5h://" + _host_port(host, str(port))
    ignored = _gvariant_strings(_gsettings_get("org.gnome.system.proxy", "ignore-hosts"))
    if ignored:
        mapping["no_proxy"] = ",".join(ignored)
    return _finish(mapping)


def detect_proxy(environ=None, platform: str | None = None) -> dict[str, str]:
    """Return lowercase proxy variables, preferring explicit env vars over OS settings."""
    env = os.environ if environ is None else environ
    explicit = _explicit(env)
    if any(key in explicit for key in PROXY_VARIABLES):
        return _finish(explicit)
    current = sys.platform if platform is None else platform
    if current == "darwin":
        detected = detect_macos_proxy()
    elif current.startswith("linux"):
        detected = detect_linux_proxy()
    else:
        detected = {}
    extra_no_proxy = explicit.get("no_proxy", "")
    if detected and extra_no_proxy:
        detected = dict(detected)
        detected["no_proxy"] = ",".join(filter(None, (detected.get("no_proxy"), extra_no_proxy)))
    return _finish(detected)


def apply_settings(environ, settings: dict[str, str], managed=()) -> set[str]:
    managed_keys = set(managed)
    for key in PROXY_KEYS:
        if key in settings:
            environ[key] = settings[key]
            managed_keys.add(key)
        elif key in managed_keys:
            environ.pop(key, None)
            managed_keys.discard(key)
    return managed_keys


def clear_managed_environment(environ=None) -> bool:
    """Drop cached proxy variables written for an old service when the launcher refreshes them."""
    target = os.environ if environ is None else environ
    if target.get(MANAGED_SERVICE_MARKER) != "1":
        return False
    for key in PROXY_KEYS:
        target.pop(key, None)
        target.pop(key.upper(), None)
    target.pop(MANAGED_SERVICE_MARKER, None)
    return True


def apply_to_environ(detected: dict[str, str] | None = None) -> dict[str, str]:
    """Apply detected proxy variables to `os.environ`, refreshing values we manage."""
    with _LOCK:
        if _RUNTIME["original"] is None:
            _RUNTIME["original"] = {
                key: value for key, value in os.environ.items() if key.lower() in PROXY_KEYS
            }
        settings = _finish(dict(detected)) if detected is not None else detect_proxy(_RUNTIME["original"])
        managed = set(_RUNTIME["managed"])
        _RUNTIME["managed"] = apply_settings(os.environ, settings, managed)
        return settings


def enriched_environ(base=None) -> dict[str, str]:
    """Return a copy of `base` with system proxy variables applied."""
    source = os.environ if base is None else base
    result = dict(source)
    for key, value in detect_proxy(source).items():
        result[key] = value
    return result


def shell_exports(settings: dict[str, str] | None = None) -> str:
    values = detect_proxy() if settings is None else settings
    return "".join(f"export {key}={shlex.quote(value)}\n" for key, value in values.items())


def _reset_runtime_state() -> None:
    with _LOCK:
        _RUNTIME["original"] = None
        _RUNTIME["managed"] = set()


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments != ["--shell"]:
        print("Usage: system_proxy.py --shell", file=sys.stderr)
        return 2
    sys.stdout.write(shell_exports())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
