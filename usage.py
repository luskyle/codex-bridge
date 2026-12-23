"""Collect DeepSeek balance, GitHub Copilot quota and Codex token speed."""

from __future__ import annotations

import concurrent.futures
import hashlib
import hmac
import json
from datetime import datetime
import math
import os
import re
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import system_proxy

HOME = Path.home()
CONFIG = HOME / ".config" / "copilot-chatgpt"
DEEPSEEK_ENV = CONFIG / "deepseek.env"
TOKEN_PLAN_ENV = CONFIG / "token-plan.env"
TOKEN_FILE = CONFIG / "github-token" / "access-token"
CACHE_FILE = CONFIG / "usage-cache.json"
LIVE_SPEED_FILE = CONFIG / "live-speed.json"
LIVE_HEATMAP_FILE = CONFIG / "speed-heatmap.json"
SESSIONS = HOME / ".codex" / "sessions"

DEEPSEEK_URL = "https://api.deepseek.com/user/balance"
COPILOT_USER_URL = "https://api.github.com/copilot_internal/user"
TOKEN_PLAN_TOKEN_URL = "https://modelstudio.cn-beijing.aliyuncs.com/modelstudio/cli/generateAccessToken"
TOKEN_PLAN_TOKEN_HOST = "modelstudio.cn-beijing.aliyuncs.com"
TOKEN_PLAN_TOKEN_PATH = "/modelstudio/cli/generateAccessToken"
TOKEN_PLAN_TOKEN_ACTION = "GenerateCLIAccessToken"
TOKEN_PLAN_TOKEN_VERSION = "2026-02-10"
TOKEN_PLAN_USAGE_API = "zeldaHttp.apikeyMgr./tokenplan/personal/api/v2/usage"
TOKEN_PLAN_GATEWAY_URL = "https://bailian-cs.console.aliyun.com/cli/api.json"
TOKEN_PLAN_WINDOW_PATTERN = re.compile(r"^per(\d+)(Hour|Day|Week|Month)(Percentage|ResetTime)$")
TOKEN_PLAN_UNIT_HOURS = {"Hour": 1, "Day": 24, "Week": 24 * 7, "Month": 24 * 30}
TOKEN_PLAN_ERROR_HINTS = {
    "BailianGateway.Team.NotAuthorised": (
        "RAM 子账号没有 Token Plan/百炼控制台团队权限："
        "请在 RAM 授予 AliyunTokenPlanReadOnlyAccess、AliyunBSSReadOnlyAccess，"
        "并在百炼控制台账号管理中分配管理员或订阅套餐权限，或改用主账号 AccessKey"
    ),
    "BailianGateway.Workspace.NotAuthorised": (
        "RAM 子账号没有业务空间权限：请由主账号或管理员为该子账号开通对应业务空间权限"
    ),
}
BALANCE_TTL = 60
QUOTA_TTL = 60
TOKEN_PLAN_TTL = 60
ERROR_TTL = 15
HTTP_TIMEOUT = 2.5
TOKEN_PLAN_HTTP_TIMEOUT = 3.0
TOKEN_PLAN_FUTURE_TIMEOUT = TOKEN_PLAN_HTTP_TIMEOUT * 2 + 1.5
LIVE_SPEED_MAX_AGE = 5.0

PLAN_NAMES = {
    "individual_max": "Copilot Max",
    "individual_pro": "Copilot Pro",
    "individual_free": "Copilot Free",
    "individual": "Copilot",
    "business": "Copilot Business",
    "enterprise": "Copilot Enterprise",
}

_LOCK = threading.Lock()
_TOKEN_PLAN_TOKEN_LOCK = threading.Lock()
_TOKEN_PLAN_TOKEN_CACHE: tuple[str, str] | None = None


class TokenPlanAuthError(RuntimeError):
    pass


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(text)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _to_float(value: object) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def read_deepseek_key() -> str:
    try:
        for line in DEEPSEEK_ENV.read_text(encoding="utf-8").splitlines():
            if line.startswith("API_GPT_DEEPSEEK="):
                return line.partition("=")[2].strip()
    except OSError:
        pass
    return ""


def _load_cache() -> dict:
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _write_cache(data: dict) -> None:
    try:
        _atomic_write(CACHE_FILE, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    except OSError:
        pass


def _cached_section(name: str, fetcher, ttl: int, error_ttl: int = ERROR_TTL) -> dict:
    now = time.time()
    with _LOCK:
        cache = _load_cache()
        entry = cache.get(name)
        if isinstance(entry, dict) and isinstance(entry.get("data"), dict):
            age = now - float(entry.get("ts") or 0)
            if age < (ttl if entry.get("ok") else error_ttl):
                return dict(entry["data"])
    try:
        data = {"ok": True, **fetcher()}
        with _LOCK:
            cache = _load_cache()
            cache[name] = {"ts": now, "ok": True, "data": data}
            _write_cache(cache)
        return data
    except Exception as error:
        message = str(error)[:300] or error.__class__.__name__
        with _LOCK:
            cache = _load_cache()
            previous = entry.get("data") if isinstance(entry, dict) and entry.get("ok") else None
            if isinstance(previous, dict):
                data = dict(previous)
                data["stale"] = True
                data["error"] = message
            else:
                data = {"ok": False, "error": message}
            cache[name] = {"ts": now, "ok": False, "data": data}
            _write_cache(cache)
        return data


def _open(request: urllib.request.Request, timeout: float = HTTP_TIMEOUT):
    settings = system_proxy.apply_to_environ()
    proxies: dict[str, str] = {}
    for scheme in ("http", "https"):
        value = settings.get(scheme + "_proxy") or settings.get("all_proxy")
        if value:
            proxies[scheme] = value
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
    return opener.open(request, timeout=timeout)


def _fetch_deepseek_balance() -> dict:
    key = read_deepseek_key()
    if not key or key == "sk-pending-deepseek-api-key":
        raise RuntimeError("DeepSeek API key 未配置")
    request = urllib.request.Request(
        DEEPSEEK_URL,
        headers={"Authorization": "Bearer " + key, "Accept": "application/json"},
    )
    with _open(request) as response:
        data = json.load(response)
    infos = data.get("balance_infos") or []
    info = next(
        (item for item in infos if isinstance(item, dict) and item.get("currency") == "CNY"),
        infos[0] if infos and isinstance(infos[0], dict) else {},
    )
    return {
        "available": bool(data.get("is_available")),
        "currency": str(info.get("currency") or "CNY"),
        "total": _to_float(info.get("total_balance")),
        "granted": _to_float(info.get("granted_balance")),
        "topped_up": _to_float(info.get("topped_up_balance")),
    }


def _parse_snapshot(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    unlimited = bool(value.get("unlimited"))
    entitlement = _to_float(value.get("entitlement"))
    used = _to_float(value.get("credits_used"))
    remaining = _to_float(value.get("remaining"))
    percent_remaining = _to_float(value.get("percent_remaining"))
    if not unlimited and percent_remaining <= 0 and entitlement > 0:
        percent_remaining = max(0.0, min(100.0, (entitlement - used) / entitlement * 100))
    remaining_credits = 0.0 if unlimited else max(0.0, entitlement - used) if entitlement > 0 else max(0.0, remaining)
    return {
        "unlimited": unlimited,
        "has_quota": bool(value.get("has_quota", True)),
        "entitlement": entitlement,
        "used": used,
        "remaining": remaining,
        "remaining_credits": remaining_credits,
        "percent_remaining": percent_remaining,
        "overage_count": _to_float(value.get("overage_count")),
    }


def _fetch_copilot_quota() -> dict:
    if not TOKEN_FILE.exists():
        raise RuntimeError("GitHub Copilot 未授权")
    token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    if not token:
        raise RuntimeError("GitHub Copilot 授权文件为空")
    headers = {
        "authorization": "token " + token,
        "accept": "application/json",
        "editor-version": "vscode/1.85.1",
        "editor-plugin-version": "copilot/1.155.0",
        "user-agent": "GithubCopilot/1.155.0",
    }
    request = urllib.request.Request(COPILOT_USER_URL, headers=headers)
    with _open(request) as response:
        data = json.load(response)
    snapshots = data.get("quota_snapshots") or {}
    premium = _parse_snapshot(snapshots.get("premium_interactions")) or {}
    chat = _parse_snapshot(snapshots.get("chat")) or {}
    completions = _parse_snapshot(snapshots.get("completions")) or {}
    return {
        "plan": str(data.get("copilot_plan") or "GitHub Copilot"),
        "reset_date": data.get("quota_reset_date"),
        "reset_date_utc": data.get("quota_reset_date_utc"),
        "premium": premium,
        "chat": chat,
        "completions": completions,
    }


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return values
    for line in lines:
        entry = line.strip()
        if not entry or entry.startswith("#") or "=" not in entry:
            continue
        name, _, value = entry.partition("=")
        values[name.strip()] = value.strip().strip("\"'")
    return values


def _token_plan_console_token() -> str:
    token_names = ("TOKEN_PLAN_CONSOLE_ACCESS_TOKEN", "BAILIAN_CONSOLE_ACCESS_TOKEN")
    for name in token_names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    values = _read_env_file(TOKEN_PLAN_ENV)
    for name in token_names:
        value = values.get(name, "").strip()
        if value:
            return value
    return ""


def _token_plan_credentials() -> dict[str, str]:
    values = _read_env_file(TOKEN_PLAN_ENV)
    sources = (
        ("BAILIAN_ACCESS_KEY_ID", "BAILIAN_ACCESS_KEY_SECRET", "BAILIAN_SECURITY_TOKEN"),
        (
            "ALIBABA_CLOUD_ACCESS_KEY_ID",
            "ALIBABA_CLOUD_ACCESS_KEY_SECRET",
            "ALIBABA_CLOUD_SECURITY_TOKEN",
        ),
    )
    for id_name, secret_name, token_name in sources:
        access_key_id = os.environ.get(id_name, "").strip()
        access_key_secret = os.environ.get(secret_name, "").strip()
        if access_key_id and access_key_secret:
            return {
                "access_key_id": access_key_id,
                "access_key_secret": access_key_secret,
                "security_token": os.environ.get(token_name, "").strip(),
            }
        access_key_id = values.get(id_name, "").strip()
        access_key_secret = values.get(secret_name, "").strip()
        if access_key_id and access_key_secret:
            return {
                "access_key_id": access_key_id,
                "access_key_secret": access_key_secret,
                "security_token": values.get(token_name, "").strip(),
            }
    return {}


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _acs3_headers(
    access_key_id: str,
    access_key_secret: str,
    action: str,
    version: str,
    host: str,
    pathname: str,
    body: str = "",
    method: str = "POST",
    query_string: str = "",
    content_type: str = "application/json",
    security_token: str = "",
    date: str | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    date = date or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    nonce = nonce or str(uuid.uuid4())
    hashed_body = _sha256_hex(body)
    headers = {
        "host": host,
        "x-acs-action": action,
        "x-acs-version": version,
        "x-acs-date": date,
        "x-acs-signature-nonce": nonce,
        "x-acs-content-sha256": hashed_body,
        "content-type": content_type,
    }
    if security_token:
        headers["x-acs-security-token"] = security_token
    signed_keys = sorted(
        key for key in headers if key in ("host", "content-type") or key.startswith("x-acs-")
    )
    canonical_headers = "".join(f"{key}:{headers[key]}\n" for key in signed_keys)
    signed_headers = ";".join(signed_keys)
    canonical_request = "\n".join(
        [method, pathname, query_string, canonical_headers, signed_headers, hashed_body]
    )
    string_to_sign = "ACS3-HMAC-SHA256\n" + _sha256_hex(canonical_request)
    signature = hmac.new(
        access_key_secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    headers["authorization"] = (
        f"ACS3-HMAC-SHA256 Credential={access_key_id},"
        f"SignedHeaders={signed_headers},Signature={signature}"
    )
    return headers


def _generate_token_plan_console_token(credentials: dict[str, str]) -> str:
    headers = _acs3_headers(
        credentials["access_key_id"],
        credentials["access_key_secret"],
        TOKEN_PLAN_TOKEN_ACTION,
        TOKEN_PLAN_TOKEN_VERSION,
        TOKEN_PLAN_TOKEN_HOST,
        TOKEN_PLAN_TOKEN_PATH,
        security_token=credentials.get("security_token", ""),
    )
    request = urllib.request.Request(
        TOKEN_PLAN_TOKEN_URL, data=b"", headers=headers, method="POST"
    )
    with _open(request, timeout=TOKEN_PLAN_HTTP_TIMEOUT) as response:
        data = json.load(response)
    if not isinstance(data, dict) or data.get("Success") is False:
        code = data.get("Code") if isinstance(data, dict) else ""
        message = data.get("Message") if isinstance(data, dict) else "响应格式无效"
        raise RuntimeError(f"生成阿里云 CLI 令牌失败：{code or message}")
    token = data.get("cliAccessToken")
    if not isinstance(token, str) or not token.strip():
        raise RuntimeError("生成阿里云 CLI 令牌失败：响应缺少 cliAccessToken")
    return token.strip()


def _get_token_plan_console_token(force: bool = False) -> str:
    global _TOKEN_PLAN_TOKEN_CACHE
    direct = _token_plan_console_token()
    if direct:
        return direct
    credentials = _token_plan_credentials()
    if not credentials:
        raise RuntimeError("未配置阿里云 AccessKey，无法查询 Token Plan 余量")
    fingerprint = hashlib.sha256(
        (credentials["access_key_id"] + ":" + credentials["access_key_secret"]).encode("utf-8")
    ).hexdigest()[:16]
    with _TOKEN_PLAN_TOKEN_LOCK:
        if not force and _TOKEN_PLAN_TOKEN_CACHE and _TOKEN_PLAN_TOKEN_CACHE[0] == fingerprint:
            return _TOKEN_PLAN_TOKEN_CACHE[1]
    token = _generate_token_plan_console_token(credentials)
    with _TOKEN_PLAN_TOKEN_LOCK:
        _TOKEN_PLAN_TOKEN_CACHE = (fingerprint, token)
    return token


def _console_failure_code(response: object) -> str | None:
    if not isinstance(response, dict):
        return None
    outer = response.get("data")
    if isinstance(outer, dict) and outer.get("success") is False:
        return str(outer.get("errorCode") or outer.get("errorMsg") or "Token Plan 控制台请求失败")
    if isinstance(outer, dict):
        data_v2 = outer.get("DataV2")
        if isinstance(data_v2, dict):
            for layer in (data_v2, data_v2.get("data")):
                if isinstance(layer, dict) and layer.get("success") is False:
                    return str(
                        layer.get("errorCode")
                        or layer.get("message")
                        or layer.get("errorMsg")
                        or "Token Plan 控制台请求失败"
                    )
    return None


def _token_plan_console_request(token: str) -> dict:
    api = TOKEN_PLAN_USAGE_API
    params = json.dumps(
        {
            "Api": api,
            "V": "1.0",
            "Data": {
                "cornerstoneParam": {
                    "protocol": "V2",
                    "console": "ONE_CONSOLE",
                    "productCode": "p_efm",
                    "switchUserType": 3,
                    "consoleSite": "BAILIAN_ALIYUN",
                }
            },
        },
        separators=(",", ":"),
    )
    body = urllib.parse.urlencode({"params": params, "region": "cn-beijing"}).encode("utf-8")
    query = urllib.parse.urlencode(
        {"action": "BroadScopeAspnGateway", "product": "sfm_bailian", "api": api}
    )
    request = urllib.request.Request(
        TOKEN_PLAN_GATEWAY_URL + "?" + query,
        data=body,
        headers={
            "Accept": "*/*",
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": "Bearer " + token,
        },
        method="POST",
    )
    with _open(request, timeout=TOKEN_PLAN_HTTP_TIMEOUT) as response:
        data = json.load(response)
    failure = _console_failure_code(data)
    if failure:
        if "NotLogined" in failure or "Login" in failure:
            raise TokenPlanAuthError(failure)
        hint = TOKEN_PLAN_ERROR_HINTS.get(failure)
        if hint:
            raise RuntimeError(f"{hint}（{failure}）")
        raise RuntimeError(failure)
    if not isinstance(data, dict):
        raise RuntimeError("Token Plan 控制台返回了无效响应")
    return data


def _find_usage_payload(value: object) -> dict | None:
    if isinstance(value, dict):
        if any(isinstance(key, str) and TOKEN_PLAN_WINDOW_PATTERN.match(key) for key in value):
            return value
        for child in value.values():
            found = _find_usage_payload(child)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_usage_payload(child)
            if found is not None:
                return found
    return None


def _token_plan_windows(response: object) -> list[dict]:
    payload = _find_usage_payload(response)
    if payload is None:
        return []
    windows: dict[str, dict] = {}
    for field, value in payload.items():
        if not isinstance(field, str):
            continue
        match = TOKEN_PLAN_WINDOW_PATTERN.match(field)
        if not match or isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        number = float(value)
        if not math.isfinite(number):
            continue
        count, unit, kind = match.groups()
        key = f"per{count}{unit}"
        window = windows.setdefault(key, {"key": key, "count": int(count), "unit": unit})
        if kind == "Percentage":
            window["used_percent"] = round(number * 100, 1)
        else:
            window["reset_time"] = int(number)
    result = sorted(
        windows.values(),
        key=lambda window: (window["count"] * TOKEN_PLAN_UNIT_HOURS[window["unit"]], window["key"]),
    )
    for window in result:
        if "used_percent" in window:
            window["remaining_percent"] = round(max(0.0, 100.0 - window["used_percent"]), 1)
    return result


def _fetch_token_plan_usage() -> dict:
    global _TOKEN_PLAN_TOKEN_CACHE
    response: dict | None = None
    for attempt in range(2):
        token = _get_token_plan_console_token(force=attempt > 0)
        try:
            response = _token_plan_console_request(token)
            break
        except TokenPlanAuthError:
            with _TOKEN_PLAN_TOKEN_LOCK:
                _TOKEN_PLAN_TOKEN_CACHE = None
            if attempt == 1:
                raise RuntimeError("百炼控制台登录已失效") from None
    windows = _token_plan_windows(response)
    primary = next((window for window in windows if window["key"] == "per1Month"), None)
    if primary is None:
        candidates = [window for window in windows if "used_percent" in window]
        if candidates:
            primary = max(
                candidates,
                key=lambda window: window["count"] * TOKEN_PLAN_UNIT_HOURS[window["unit"]],
            )
    data: dict = {"has_quota": bool(primary and "used_percent" in primary), "windows": windows}
    if primary is not None:
        data["primary"] = primary
    if data["has_quota"]:
        data["used_percent"] = primary["used_percent"]
        data["remaining_percent"] = primary["remaining_percent"]
        if "reset_time" in primary:
            data["reset_time"] = primary["reset_time"]
    return data


def _parse_timestamp(value: object) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _tail_lines(path: Path, size: int = 262144) -> list[str]:
    try:
        with path.open("rb") as file:
            file.seek(0, os.SEEK_END)
            end = file.tell()
            start = max(0, end - size)
            file.seek(start)
            data = file.read()
    except OSError:
        return []
    lines = data.decode("utf-8", "replace").splitlines()
    if start > 0 and lines:
        lines = lines[1:]
    return lines


def live_token_counter(thread_id: str | None = None) -> dict | None:
    """Return the latest cumulative output token count from the newest session file."""
    files = _session_files(limit=10 if thread_id else 3)
    candidates: list[Path] = []
    if thread_id:
        candidates = [path for path in files if thread_id in path.name]
        if not candidates:
            for path in files[:10]:
                try:
                    with path.open(encoding="utf-8", errors="replace") as file:
                        first = file.readline()
                except OSError:
                    continue
                if thread_id in first:
                    candidates = [path]
                    break
    if not candidates:
        candidates = files
    for path in candidates:
        latest = None
        for line in _tail_lines(path):
            if '"token_usage_record"' not in line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            payload = event.get("payload") or {}
            usage = payload.get("thread_token_usage") or {}
            tokens = usage.get("output_tokens")
            if isinstance(tokens, bool) or not isinstance(tokens, (int, float)) or tokens < 0:
                continue
            latest = {
                "tokens": int(tokens),
                "timestamp": _parse_timestamp(event.get("timestamp")),
                "model": str(payload.get("model") or ""),
                "session_file": path.name,
            }
        if latest is not None:
            return latest
    return None


class LiveSpeedSampler:
    """Compute live output token speed from cumulative counter deltas over a rolling window."""

    def __init__(self, window: float = 10.0) -> None:
        self.window = window
        self._session: str | None = None
        self._samples: list[tuple[float, int]] = []

    def reset(self) -> None:
        self._session = None
        self._samples = []

    def update(self, counter: dict | None, now: float | None = None) -> float | None:
        if not isinstance(counter, dict):
            return None
        tokens = counter.get("tokens")
        if isinstance(tokens, bool) or not isinstance(tokens, (int, float)) or tokens < 0:
            return None
        now = float(time.time() if now is None else now)
        session = str(counter.get("session_file") or "")
        if session != self._session:
            self._session = session
            self._samples = [(now, int(tokens))]
            return 0.0
        if self._samples and int(tokens) < self._samples[-1][1]:
            self._samples = [(now, int(tokens))]
            return 0.0
        self._samples.append((now, int(tokens)))
        cutoff = now - self.window
        while len(self._samples) > 2 and self._samples[1][0] <= cutoff:
            self._samples.pop(0)
        base_time, base_tokens = self._samples[0]
        elapsed = now - base_time
        if elapsed <= 0:
            return 0.0
        return max(0.0, (int(tokens) - base_tokens) / elapsed)


_LIVE_LOCK = threading.Lock()
_LIVE_SAMPLER = LiveSpeedSampler()


def live_speed(thread_id: str | None = None, now: float | None = None) -> dict | None:
    counter = live_token_counter(thread_id)
    if counter is None:
        return None
    with _LIVE_LOCK:
        speed = _LIVE_SAMPLER.update(counter, now=now)
    if speed is None:
        return None
    return {
        "tokens_per_second": round(speed, 1),
        "tokens": counter["tokens"],
        "model": counter.get("model") or "",
        "updated_at": counter.get("timestamp"),
        "sampled_at": float(time.time() if now is None else now),
    }


def _session_files(limit: int = 30) -> list[Path]:
    if not SESSIONS.exists():
        return []
    try:
        files = [path for path in SESSIONS.rglob("*.jsonl") if path.is_file()]
        files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        return []
    return files[:limit]


def _parse_session_file(path: Path) -> list[dict]:
    records: dict[str, dict] = {}
    tasks: dict[str, dict] = {}
    try:
        with path.open(encoding="utf-8", errors="replace") as file:
            for line in file:
                if '"token_usage_record"' not in line and '"task_complete"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                event_type = event.get("type")
                payload = event.get("payload") or {}
                if not isinstance(payload, dict):
                    continue
                if event_type == "token_usage_record":
                    key = payload.get("turn_id") or payload.get("root_turn_id") or payload.get("response_id")
                    if isinstance(key, str):
                        records[key] = payload
                elif event_type == "event_msg" and payload.get("type") == "task_complete":
                    key = payload.get("turn_id") or payload.get("root_turn_id")
                    if isinstance(key, str):
                        tasks[key] = payload
    except OSError:
        return []
    metrics = []
    for key, record in records.items():
        task = tasks.get(key) or {}
        if task.get("error"):
            continue
        usage = record.get("turn_token_usage") or record.get("usage") or {}
        output_tokens = int(_to_float(usage.get("output_tokens")))
        if output_tokens <= 0 or not task:
            continue
        duration_ms = int(_to_float(task.get("duration_ms")))
        ttft_ms = int(_to_float(task.get("time_to_first_token_ms")))
        tokens_per_second = output_tokens / (duration_ms / 1000) if duration_ms > 0 else None
        decode_tokens_per_second = (
            output_tokens / ((duration_ms - ttft_ms) / 1000)
            if duration_ms > ttft_ms > 0
            else None
        )
        metrics.append(
            {
                "turn_id": key,
                "model": record.get("model") or "",
                "input_tokens": int(_to_float(usage.get("input_tokens"))),
                "cached_input_tokens": int(_to_float(usage.get("cached_input_tokens"))),
                "output_tokens": output_tokens,
                "reasoning_tokens": int(_to_float(usage.get("reasoning_output_tokens"))),
                "total_tokens": int(_to_float(usage.get("total_tokens"))),
                "duration_ms": duration_ms,
                "ttft_ms": ttft_ms,
                "tokens_per_second": round(tokens_per_second, 1) if tokens_per_second is not None else None,
                "decode_tokens_per_second": (
                    round(decode_tokens_per_second, 1) if decode_tokens_per_second is not None else None
                ),
                "completed_at": task.get("completed_at"),
            }
        )
    metrics.sort(key=lambda item: item.get("completed_at") or 0)
    return metrics


def get_speed(thread_id: str | None = None, limit: int = 5) -> dict | None:
    live = _monitor_live_speed() or live_speed(thread_id)
    files = _session_files()
    if not files:
        if live is None:
            return None
        return {
            "thread_id": thread_id,
            "session_file": None,
            "latest": None,
            "recent": [],
            "live": live,
        }
    target = None
    if thread_id:
        target = next((path for path in files if thread_id in path.name), None)
        if target is None:
            for path in files[:10]:
                try:
                    with path.open(encoding="utf-8", errors="replace") as file:
                        first = file.readline()
                except OSError:
                    continue
                if thread_id in first:
                    target = path
                    break
    if target is None:
        for path in files:
            if _parse_session_file(path):
                target = path
                break
    metrics = _parse_session_file(target) if target is not None else []
    if not metrics:
        if live is None:
            return None
        return {
            "thread_id": thread_id,
            "session_file": target.name if target is not None else None,
            "latest": None,
            "recent": [],
            "live": live,
        }
    recent = metrics[-limit:]
    return {
        "thread_id": thread_id,
        "session_file": target.name,
        "latest": recent[-1],
        "recent": recent,
        "live": live,
    }


def read_live_speed(max_age: float = LIVE_SPEED_MAX_AGE) -> dict | None:
    """Read the rolling series written by speed_monitor.py in the gateway process."""
    try:
        data = json.loads(LIVE_SPEED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    updated = data.get("updated_at")
    if isinstance(updated, bool) or not isinstance(updated, (int, float)):
        return None
    series: list[tuple[float, float]] = []
    for point in data.get("series") or []:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            continue
        ts, value = point
        if isinstance(ts, bool) or isinstance(value, bool):
            continue
        if isinstance(ts, (int, float)) and isinstance(value, (int, float)):
            series.append((float(ts), float(value)))
    speed = data.get("tokens_per_second")
    if isinstance(speed, bool) or not isinstance(speed, (int, float)):
        speed = None
    ttft = data.get("ttft")
    if isinstance(ttft, bool) or not isinstance(ttft, (int, float)):
        ttft = None
    return {
        "updated_at": float(updated),
        "fresh": time.time() - float(updated) <= max_age,
        "tokens_per_second": round(float(speed), 1) if speed is not None else None,
        "active": bool(data.get("active")),
        "model": str(data.get("model") or ""),
        "estimated_tokens": int(_to_float(data.get("estimated_tokens"))),
        "elapsed": _to_float(data.get("elapsed")),
        "ttft": float(ttft) if ttft is not None else None,
        "series": series,
    }


def read_speed_heatmap() -> list[tuple[float, float]]:
    """Read the 24-hour 4-second average speed buckets written by speed_monitor.py."""
    try:
        data = json.loads(LIVE_HEATMAP_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    points: list[tuple[float, float]] = []
    for item in data.get("values") or []:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        ts, value = item
        if isinstance(ts, bool) or isinstance(value, bool):
            continue
        if not isinstance(ts, (int, float)) or not isinstance(value, (int, float)):
            continue
        if float(value) > 0:
            points.append((float(ts), float(value)))
    return points


def _monitor_live_speed() -> dict | None:
    monitor = read_live_speed()
    if monitor is None or not monitor.get("fresh"):
        return None
    return {
        "tokens_per_second": monitor.get("tokens_per_second"),
        "tokens": monitor.get("estimated_tokens", 0),
        "model": monitor.get("model") or "",
        "active": monitor.get("active", False),
        "source": "gateway",
        "sampled_at": monitor.get("updated_at"),
    }


def _cached_only(name: str) -> dict:
    entry = _load_cache().get(name)
    if isinstance(entry, dict) and isinstance(entry.get("data"), dict):
        data = dict(entry["data"])
        if not entry.get("ok"):
            data["stale"] = True
        return data
    return {"ok": False, "error": "尚未获取"}


def cached_snapshot(thread_id: str | None = None) -> dict:
    return {
        "fetched_at": time.time(),
        "deepseek": _cached_only("deepseek"),
        "copilot": _cached_only("copilot"),
        "token_plan": _cached_only("token_plan"),
        "speed": get_speed(thread_id),
    }


def usage_snapshot(thread_id: str | None = None) -> dict:
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        deepseek_future = pool.submit(_cached_section, "deepseek", _fetch_deepseek_balance, BALANCE_TTL)
        copilot_future = pool.submit(_cached_section, "copilot", _fetch_copilot_quota, QUOTA_TTL)
        token_plan_future = pool.submit(
            _cached_section, "token_plan", _fetch_token_plan_usage, TOKEN_PLAN_TTL
        )
        try:
            deepseek = deepseek_future.result(timeout=HTTP_TIMEOUT + 1.5)
        except Exception as error:
            deepseek = {"ok": False, "error": str(error)[:300]}
        try:
            copilot = copilot_future.result(timeout=HTTP_TIMEOUT + 1.5)
        except Exception as error:
            copilot = {"ok": False, "error": str(error)[:300]}
        try:
            token_plan = token_plan_future.result(timeout=TOKEN_PLAN_FUTURE_TIMEOUT)
        except Exception as error:
            token_plan = {"ok": False, "error": str(error)[:300]}
    return {
        "fetched_at": time.time(),
        "deepseek": deepseek,
        "copilot": copilot,
        "token_plan": token_plan,
        "speed": get_speed(thread_id),
    }


def money_symbol(currency: str) -> str:
    return {"CNY": "¥", "USD": "$"}.get(currency, currency + " ")


def format_amount(value: float) -> str:
    return f"{value:,.2f}"


def copilot_plan_name(plan: str | None) -> str:
    return PLAN_NAMES.get(plan or "", plan or "Copilot")


def deepseek_summary(deepseek: dict | None) -> str:
    if not isinstance(deepseek, dict):
        return "DeepSeek 未知"
    if not deepseek.get("ok"):
        return "DeepSeek 不可用"
    symbol = money_symbol(str(deepseek.get("currency") or "CNY"))
    return f"DeepSeek {symbol}{format_amount(_to_float(deepseek.get('total')))}"


def deepseek_detail(deepseek: dict | None) -> str:
    if not isinstance(deepseek, dict) or not deepseek.get("ok"):
        return str((deepseek or {}).get("error") or "点击刷新重试")
    symbol = money_symbol(str(deepseek.get("currency") or "CNY"))
    state = "可用" if deepseek.get("available") else "账户不可用"
    stale = " · 缓存" if deepseek.get("stale") else ""
    return (
        f"{state} · 充值 {symbol}{format_amount(_to_float(deepseek.get('topped_up')))}"
        f" · 赠送 {symbol}{format_amount(_to_float(deepseek.get('granted')))}{stale}"
    )


def copilot_summary(copilot: dict | None) -> str:
    if not isinstance(copilot, dict):
        return "Copilot 未知"
    if not copilot.get("ok"):
        return "Copilot 不可用"
    plan = copilot_plan_name(copilot.get("plan"))
    premium = copilot.get("premium") or {}
    if premium.get("unlimited"):
        return f"{plan} 无限"
    percent = _to_float(premium.get("percent_remaining"))
    if percent <= 0 or premium.get("has_quota") is False:
        used = _to_float(premium.get("used"))
        entitlement = _to_float(premium.get("entitlement"))
        if entitlement > 0:
            return f"{plan} 剩余 0%（已用 {used:g}/{entitlement:g}）"
        return f"{plan} 剩余 0%"
    return f"{plan} 剩余 {percent:.0f}%"


def copilot_detail(copilot: dict | None) -> str:
    if not isinstance(copilot, dict) or not copilot.get("ok"):
        return str((copilot or {}).get("error") or "点击刷新重试")
    premium = copilot.get("premium") or {}
    reset = f" · 重置 {copilot.get('reset_date')}" if copilot.get("reset_date") else ""
    stale = " · 缓存" if copilot.get("stale") else ""
    if premium.get("unlimited"):
        return f"高级请求无限{reset}{stale}"
    used = _to_float(premium.get("used"))
    entitlement = _to_float(premium.get("entitlement"))
    remaining = _to_float(premium.get("remaining_credits"))
    return f"已用 {used:g}/{entitlement:g} · 剩余 {remaining:g}{reset}{stale}"


def _format_percent(value: float) -> str:
    rounded = round(value, 1)
    if rounded == int(rounded):
        return f"{int(rounded)}%"
    return f"{rounded:.1f}%"


def _token_plan_window_label(window: dict) -> str:
    count = window.get("count")
    unit = window.get("unit")
    if count == 1 and unit == "Month":
        return "本月"
    if count == 1 and unit == "Week":
        return "本周"
    if count == 1 and unit == "Day":
        return "今日"
    if unit == "Hour":
        return f"{count} 小时"
    if unit == "Day":
        return f"{count} 天"
    if unit == "Week":
        return f"{count} 周"
    return f"{count} 个月"


def token_plan_summary(token_plan: dict | None) -> str:
    if not isinstance(token_plan, dict):
        return "Token Plan 未知"
    if not token_plan.get("ok"):
        if "未配置" in str(token_plan.get("error") or ""):
            return "Token Plan 未配置"
        return "Token Plan 不可用"
    if not token_plan.get("has_quota"):
        return "Token Plan 无额度数据"
    return f"Token Plan 剩余 {_format_percent(_to_float(token_plan.get('remaining_percent')))}"


def token_plan_detail(token_plan: dict | None) -> str:
    if not isinstance(token_plan, dict) or not token_plan.get("ok"):
        return str((token_plan or {}).get("error") or "点击刷新重试")
    if not token_plan.get("has_quota"):
        return "控制台未返回额度窗口"
    primary = token_plan.get("primary") or {}
    if not isinstance(primary, dict):
        primary = {}
    parts = [
        f"{_token_plan_window_label(primary)}已用 "
        f"{_format_percent(_to_float(primary.get('used_percent')))}"
    ]
    reset_time = primary.get("reset_time")
    if isinstance(reset_time, (int, float)) and reset_time > 0:
        parts.append("重置 " + time.strftime("%Y-%m-%d", time.localtime(reset_time / 1000)))
    if token_plan.get("stale"):
        parts.append("缓存")
    return " · ".join(parts)


def _live_speed_value(speed: dict | None) -> float | None:
    live = speed.get("live") if isinstance(speed, dict) else None
    if not isinstance(live, dict):
        return None
    value = live.get("tokens_per_second")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def speed_number(speed: dict | None) -> float | None:
    live = _live_speed_value(speed)
    if live is not None and live > 0:
        return live
    latest = (speed or {}).get("latest") if isinstance(speed, dict) else None
    if isinstance(latest, dict):
        value = latest.get("tokens_per_second")
        if not isinstance(value, bool) and isinstance(value, (int, float)):
            return float(value)
    return None


def speed_value(speed: dict | None) -> str:
    value = speed_number(speed)
    if value is None:
        return "暂无速度"
    return f"{value:.0f} tok/s"


def speed_detail(speed: dict | None) -> str:
    latest = (speed or {}).get("latest") if isinstance(speed, dict) else None
    live = speed.get("live") if isinstance(speed, dict) else None
    live_value = _live_speed_value(speed)
    parts = []
    if live_value is not None:
        if live_value > 0:
            parts.append(f"实时 {live_value:.0f} tok/s")
        elif isinstance(latest, dict):
            parts.append("空闲")
    if isinstance(latest, dict):
        if latest.get("decode_tokens_per_second") is not None:
            parts.append(f"解码 {latest['decode_tokens_per_second']:.0f} tok/s")
        if latest.get("ttft_ms"):
            parts.append(f"首字 {latest['ttft_ms'] / 1000:.2f}s")
        parts.append(f"输出 {latest.get('output_tokens', 0)} tok")
        if latest.get("model"):
            parts.append(str(latest["model"]))
    elif isinstance(live, dict):
        parts.append(f"已输出 {live.get('tokens', 0)} tok")
        if live.get("model"):
            parts.append(str(live["model"]))
    if not parts:
        return "完成一轮对话后显示"
    return " · ".join(parts)
