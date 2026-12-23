"""Measure live streamed output token speed at the local gateway.

The tracker observes LiteLLM streaming chunks, estimates output tokens with
tiktoken, and writes a small rolling JSON series to
~/.config/copilot-chatgpt/live-speed.json for the GUI, statusline and
dashboard to read without extra ports or network requests.
"""

from __future__ import annotations

import collections
import json
import logging
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from litellm.integrations.custom_logger import CustomLogger

try:
    import tiktoken
except Exception:  # pragma: no cover - tiktoken is optional at runtime
    tiktoken = None

LOGGER = logging.getLogger("codex_bridge_speed_monitor")

SPEED_DIR = Path.home() / ".config" / "copilot-chatgpt"
SPEED_FILE = SPEED_DIR / "live-speed.json"
SPEED_HEATMAP_FILE = SPEED_DIR / "speed-heatmap.json"
SAMPLE_INTERVAL = 1.0
WINDOW_SECONDS = 3.0
SERIES_LIMIT = 240
HEATMAP_BUCKET_SECONDS = 10
HEATMAP_WINDOW_SECONDS = 24 * 3600
HEATMAP_MAX_POINTS = HEATMAP_WINDOW_SECONDS // HEATMAP_BUCKET_SECONDS
MAX_REQUESTS = 8

NON_TEXT_DELTA_TYPES = {"response.audio.delta"}

RESPONSES_DONE_FIELDS = {
    "response.output_text.done": "text",
    "response.reasoning_text.done": "text",
    "response.reasoning_summary_text.done": "text",
    "response.refusal.done": "refusal",
    "response.function_call_arguments.done": "arguments",
    "response.custom_tool_call_input.done": "input",
    "response.mcp_call_arguments.done": "arguments",
}

_ENCODING: Any = None
if tiktoken is not None:
    try:
        _ENCODING = tiktoken.get_encoding("o200k_base")
    except Exception:  # pragma: no cover - model data may be unavailable
        _ENCODING = None


def mapping(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        try:
            return value.model_dump(exclude_none=True)
        except Exception:
            try:
                return value.model_dump()
            except Exception:
                return {}
    return {}


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    if _ENCODING is not None:
        try:
            return len(_ENCODING.encode_ordinary(text))
        except Exception:
            pass
    return max(1, len(text) // 4)


def request_key(data: dict) -> str:
    return str(data.get("litellm_call_id") or id(data))


def event_type_name(value: Any) -> str:
    if isinstance(value, str):
        return value
    inner = getattr(value, "value", None)
    if isinstance(inner, str):
        return inner
    return str(value) if value is not None else ""


def _responses_part_key(event_type: str, chunk: dict) -> tuple:
    return (
        event_type,
        chunk.get("item_id", chunk.get("output_index", 0)),
        chunk.get("output_index", 0),
        chunk.get("content_index", 0),
        chunk.get("summary_index", 0),
    )


def _sse_events(event: Any) -> list[dict]:
    if isinstance(event, bytes):
        event = event.decode("utf-8", "replace")
    if not isinstance(event, str):
        return []
    parsed: list[dict] = []
    for line in event.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            value = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            parsed.append(value)
    return parsed


class LiveSpeedTracker:
    def __init__(
        self, clock=time.monotonic, wall=time.time, load_heatmap: bool = False
    ) -> None:
        self.clock = clock
        self.wall = wall
        self.lock = threading.RLock()
        self.requests: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self.series: collections.deque[tuple[float, float]] = collections.deque(maxlen=SERIES_LIMIT)
        self.heatmap: collections.deque[tuple[float, float]] = collections.deque(
            maxlen=HEATMAP_MAX_POINTS
        )
        self._heatmap_bucket: float | None = None
        self._heatmap_speeds: list[float] = []
        self._thread: threading.Thread | None = None
        self._started_lock = threading.Lock()
        self._last_model = ""
        self._last_state: dict = {"estimated_tokens": 0, "elapsed": 0.0, "ttft": None}
        if load_heatmap:
            self._load_heatmap()

    def _load_heatmap(self) -> None:
        try:
            data = json.loads(SPEED_HEATMAP_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        cutoff = self.wall() - HEATMAP_WINDOW_SECONDS
        values = []
        for point in data.get("values") or []:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                continue
            ts, value = point
            if isinstance(ts, bool) or isinstance(value, bool):
                continue
            if not isinstance(ts, (int, float)) or not isinstance(value, (int, float)):
                continue
            if float(ts) >= cutoff and float(value) > 0:
                values.append((float(ts), round(float(value), 1)))
        values.sort()
        self.heatmap.extend(values[-HEATMAP_MAX_POINTS:])

    def _prune_heatmap(self, wall: float) -> None:
        cutoff = wall - HEATMAP_WINDOW_SECONDS
        while self.heatmap and self.heatmap[0][0] < cutoff:
            self.heatmap.popleft()

    def _record_heatmap(self, wall: float, speed: float) -> bool:
        bucket = float(int(wall) // HEATMAP_BUCKET_SECONDS * HEATMAP_BUCKET_SECONDS)
        recorded = False
        if self._heatmap_bucket is None:
            self._heatmap_bucket = bucket
        elif bucket != self._heatmap_bucket:
            if self._heatmap_speeds:
                average = sum(self._heatmap_speeds) / len(self._heatmap_speeds)
                if average > 0:
                    self.heatmap.append((self._heatmap_bucket, round(average, 1)))
                    recorded = True
            self._heatmap_bucket = bucket
            self._heatmap_speeds = []
        self._heatmap_speeds.append(max(0.0, float(speed)))
        self._prune_heatmap(wall)
        return recorded

    def _heatmap_payload(self, wall: float) -> dict:
        return {
            "updated_at": wall,
            "bucket_seconds": HEATMAP_BUCKET_SECONDS,
            "window_seconds": HEATMAP_WINDOW_SECONDS,
            "values": [[ts, value] for ts, value in self.heatmap],
        }

    def ensure_thread(self) -> None:
        with self._started_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._loop, name="codex-bridge-speed-monitor", daemon=True
            )
            self._thread.start()

    def _loop(self) -> None:
        while True:
            try:
                self.sample()
            except Exception:  # pragma: no cover - never break gateway requests
                LOGGER.debug("speed monitor sample failed", exc_info=True)
            time.sleep(SAMPLE_INTERVAL)

    def start(self, key: str, model: Any) -> None:
        with self.lock:
            if key not in self.requests:
                self.requests[key] = {
                    "id": uuid.uuid4().hex[:12],
                    "model": str(model or "unknown")[:120],
                    "started": self.clock(),
                    "first": None,
                    "last": None,
                    "ended": None,
                    "status": "waiting",
                    "parts": {},
                    "frozen_tokens": 0,
                    "estimated_tokens": 0,
                    "actual_tokens": None,
                    "samples": collections.deque(maxlen=150),
                    "last_counted": 0.0,
                    "dirty": False,
                }
            while len(self.requests) > MAX_REQUESTS:
                finished = next(
                    (item for item, record in self.requests.items() if record["ended"] is not None),
                    None,
                )
                if finished is None:
                    break
                del self.requests[finished]

    def _count(self, record: dict, now: float, force: bool = False) -> None:
        if not record["dirty"]:
            return
        if not force and now - record["last_counted"] < 0.25:
            return
        token_count = record["frozen_tokens"]
        for part_key, text in list(record["parts"].items()):
            if len(text) > 65536:
                prefix, text = text[:-4096], text[-4096:]
                frozen = estimate_tokens(prefix)
                record["frozen_tokens"] += frozen
                token_count += frozen
                record["parts"][part_key] = text
            token_count += estimate_tokens(text)
        record["estimated_tokens"] = token_count
        record["last_counted"] = now
        record["dirty"] = False
        record["samples"].append((now, token_count))

    def _observe_mapping(self, record: dict, chunk: dict, now: float) -> None:
        pieces: list[tuple[Any, Any]] = []
        event_type = event_type_name(chunk.get("type"))
        if event_type not in NON_TEXT_DELTA_TYPES:
            delta = chunk.get("delta")
            part_key = _responses_part_key(event_type or "delta", chunk)
            if isinstance(delta, str):
                pieces.append((part_key, delta))
            elif isinstance(delta, dict):
                for field in ("content", "text", "reasoning_content", "reasoning", "refusal"):
                    pieces.append(((*part_key, field), delta.get(field)))
        for choice in chunk.get("choices") or []:
            choice = choice if isinstance(choice, dict) else mapping(choice)
            if not choice:
                continue
            index = choice.get("index", 0)
            delta = mapping(choice.get("delta"))
            for field in ("content", "reasoning_content", "reasoning", "text", "refusal"):
                pieces.append(((index, field), delta.get(field)))
            for tool in delta.get("tool_calls") or []:
                tool = tool if isinstance(tool, dict) else mapping(tool)
                if not tool:
                    continue
                pieces.append(
                    (
                        (index, "tool", tool.get("index", 0)),
                        mapping(tool.get("function")).get("arguments"),
                    )
                )
            function_call = mapping(delta.get("function_call"))
            if function_call:
                pieces.append(((index, "function_call"), function_call.get("arguments")))
            pieces.append(((index, "text"), choice.get("text")))
        if event_type in RESPONSES_DONE_FIELDS:
            final_text = chunk.get(RESPONSES_DONE_FIELDS[event_type])
            if isinstance(final_text, str) and final_text:
                delta_type = event_type[: -len(".done")] + ".delta"
                part_key = _responses_part_key(delta_type, chunk)
                current = record["parts"].get(part_key, "")
                if not current:
                    pieces.append((part_key, final_text))
                elif final_text.startswith(current) and len(final_text) > len(current):
                    pieces.append((part_key, final_text[len(current) :]))
        for part_key, text in pieces:
            if not isinstance(text, str) or not text:
                continue
            if record["first"] is None:
                record["first"] = now
                record["samples"].append((now, 0))
            record["last"] = now
            record["status"] = "streaming"
            record["parts"][part_key] = record["parts"].get(part_key, "") + text
            record["dirty"] = True
        usage = mapping(mapping(chunk.get("response")).get("usage") or chunk.get("usage"))
        actual = usage.get("output_tokens", usage.get("completion_tokens"))
        if isinstance(actual, int) and not isinstance(actual, bool):
            record["actual_tokens"] = actual
        if event_type in {"response.failed", "error"}:
            record["status"] = "error"
        elif event_type == "response.incomplete":
            record["status"] = "incomplete"

    def observe(self, key: str, event: Any) -> None:
        now = self.clock()
        with self.lock:
            record = self.requests.get(key)
            if record is None or record["ended"] is not None:
                return
            if isinstance(event, (str, bytes)):
                for chunk in _sse_events(event):
                    self._observe_mapping(record, chunk, now)
            else:
                chunk = mapping(event)
                if chunk:
                    self._observe_mapping(record, chunk, now)
            self._count(record, now)

    def finish(self, key: str, status: str = "done") -> None:
        with self.lock:
            record = self.requests.get(key)
            if record is None or record["ended"] is not None:
                return
            now = self.clock()
            self._count(record, now, force=True)
            record["ended"] = now
            if record["status"] not in {"error", "incomplete"}:
                record["status"] = status

    def _current(self, now: float) -> dict:
        active = [
            record
            for record in self.requests.values()
            if record["ended"] is None and record["status"] in {"waiting", "streaming"}
        ]
        if not active:
            return {
                "speed": 0.0,
                "active": False,
                "model": self._last_model,
                **self._last_state,
            }
        record = active[-1]
        speed = 0.0
        if record["first"] is not None:
            recent = [sample for sample in record["samples"] if sample[0] >= now - WINDOW_SECONDS]
            if len(recent) >= 2:
                base_time, base_tokens = recent[0]
                duration = now - base_time
                if duration >= 0.2:
                    speed = max(
                        0.0, (record["estimated_tokens"] - base_tokens) / duration
                    )
            elif record["last"] is not None:
                if now - record["last"] >= WINDOW_SECONDS:
                    speed = 0.0
                elif record["last"] - record["first"] >= 0.2:
                    speed = record["estimated_tokens"] / (record["last"] - record["first"])
        state = {
            "estimated_tokens": record["estimated_tokens"],
            "elapsed": max(0.0, now - record["started"]),
            "ttft": record["first"] - record["started"] if record["first"] is not None else None,
        }
        return {
            "speed": speed,
            "active": True,
            "model": record["model"],
            **state,
        }

    def sample(self, wall_now: float | None = None) -> dict | None:
        now = self.clock()
        wall = float(self.wall() if wall_now is None else wall_now)
        with self.lock:
            if not self.requests and not self.series:
                return None
            current = self._current(now)
            if current["active"]:
                self._last_model = current["model"]
                self._last_state = {
                    "estimated_tokens": current["estimated_tokens"],
                    "elapsed": current["elapsed"],
                    "ttft": current["ttft"],
                }
            speed = round(float(current["speed"]), 1)
            self.series.append((round(wall, 3), speed))
            heatmap_payload = None
            if self._record_heatmap(wall, speed):
                heatmap_payload = self._heatmap_payload(wall)
            payload = {
                "updated_at": wall,
                "tokens_per_second": speed,
                "active": bool(current["active"]),
                "model": current["model"],
                "estimated_tokens": int(current["estimated_tokens"]),
                "elapsed": round(float(current["elapsed"]), 2),
                "ttft": round(current["ttft"], 2) if current["ttft"] is not None else None,
                "series": [[ts, value] for ts, value in self.series],
            }
        _atomic_write_speed(payload)
        if heatmap_payload is not None:
            _atomic_write_json(SPEED_HEATMAP_FILE, heatmap_payload)
        return payload


def _atomic_write_json(path: Path, payload: dict) -> None:
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(payload, file, ensure_ascii=False)
            os.replace(name, path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
    except OSError:  # pragma: no cover - disk failures must not affect requests
        LOGGER.debug("speed monitor could not write %s", path, exc_info=True)


def _atomic_write_speed(payload: dict) -> None:
    _atomic_write_json(SPEED_FILE, payload)


class SpeedMonitorCallback(CustomLogger):
    def __init__(self) -> None:
        super().__init__()
        self.tracker = LiveSpeedTracker(load_heatmap=True)
        self.tracker.ensure_thread()

    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        try:
            if isinstance(data, dict) and data.get("stream"):
                self.tracker.start(request_key(data), data.get("model"))
        except Exception:  # pragma: no cover
            LOGGER.debug("speed monitor pre-call failed", exc_info=True)
        return None

    async def async_post_call_streaming_iterator_hook(
        self, user_api_key_dict, response, request_data
    ):
        key = request_key(request_data)
        try:
            self.tracker.start(key, request_data.get("model"))
        except Exception:  # pragma: no cover
            pass
        status = "cancelled"
        try:
            async for event in response:
                try:
                    self.tracker.observe(key, event)
                except Exception:  # pragma: no cover
                    LOGGER.debug("speed monitor chunk observation failed", exc_info=True)
                yield event
            status = "done"
        except Exception:
            status = "error"
            raise
        finally:
            try:
                self.tracker.finish(key, status)
            except Exception:  # pragma: no cover
                pass

    async def async_post_call_failure_hook(
        self, request_data, original_exception, user_api_key_dict, traceback_str=None
    ):
        try:
            self.tracker.finish(request_key(request_data), "error")
        except Exception:  # pragma: no cover
            pass
        return None


proxy_handler_instance = SpeedMonitorCallback()
