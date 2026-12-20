"""Collect DeepSeek balance, GitHub Copilot quota and Codex token speed."""

from __future__ import annotations

import concurrent.futures
import json
import os
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import system_proxy

HOME = Path.home()
CONFIG = HOME / ".config" / "copilot-chatgpt"
DEEPSEEK_ENV = CONFIG / "deepseek.env"
TOKEN_FILE = CONFIG / "github-token" / "access-token"
CACHE_FILE = CONFIG / "usage-cache.json"
SESSIONS = HOME / ".codex" / "sessions"

DEEPSEEK_URL = "https://api.deepseek.com/user/balance"
COPILOT_USER_URL = "https://api.github.com/copilot_internal/user"
BALANCE_TTL = 60
QUOTA_TTL = 60
ERROR_TTL = 15
HTTP_TIMEOUT = 2.5

PLAN_NAMES = {
    "individual_max": "Copilot Max",
    "individual_pro": "Copilot Pro",
    "individual_free": "Copilot Free",
    "individual": "Copilot",
    "business": "Copilot Business",
    "enterprise": "Copilot Enterprise",
}

_LOCK = threading.Lock()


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


def _open(request: urllib.request.Request):
    settings = system_proxy.apply_to_environ()
    proxies: dict[str, str] = {}
    for scheme in ("http", "https"):
        value = settings.get(scheme + "_proxy") or settings.get("all_proxy")
        if value:
            proxies[scheme] = value
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
    return opener.open(request, timeout=HTTP_TIMEOUT)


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
    files = _session_files()
    if not files:
        return None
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
    if target is None:
        return None
    metrics = _parse_session_file(target)
    if not metrics:
        return None
    recent = metrics[-limit:]
    return {
        "thread_id": thread_id,
        "session_file": target.name,
        "latest": recent[-1],
        "recent": recent,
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
        "speed": get_speed(thread_id),
    }


def usage_snapshot(thread_id: str | None = None) -> dict:
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        deepseek_future = pool.submit(_cached_section, "deepseek", _fetch_deepseek_balance, BALANCE_TTL)
        copilot_future = pool.submit(_cached_section, "copilot", _fetch_copilot_quota, QUOTA_TTL)
        try:
            deepseek = deepseek_future.result(timeout=HTTP_TIMEOUT + 1.5)
        except Exception as error:
            deepseek = {"ok": False, "error": str(error)[:300]}
        try:
            copilot = copilot_future.result(timeout=HTTP_TIMEOUT + 1.5)
        except Exception as error:
            copilot = {"ok": False, "error": str(error)[:300]}
    return {
        "fetched_at": time.time(),
        "deepseek": deepseek,
        "copilot": copilot,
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


def speed_value(speed: dict | None) -> str:
    latest = (speed or {}).get("latest") if isinstance(speed, dict) else None
    if not isinstance(latest, dict) or latest.get("tokens_per_second") is None:
        return "暂无速度"
    return f"{latest['tokens_per_second']:.0f} tok/s"


def speed_detail(speed: dict | None) -> str:
    latest = (speed or {}).get("latest") if isinstance(speed, dict) else None
    if not isinstance(latest, dict):
        return "完成一轮对话后显示"
    parts = []
    if latest.get("decode_tokens_per_second") is not None:
        parts.append(f"解码 {latest['decode_tokens_per_second']:.0f} tok/s")
    if latest.get("ttft_ms"):
        parts.append(f"首字 {latest['ttft_ms'] / 1000:.2f}s")
    parts.append(f"输出 {latest.get('output_tokens', 0)} tok")
    if latest.get("model"):
        parts.append(str(latest["model"]))
    return " · ".join(parts)
