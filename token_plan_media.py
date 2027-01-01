#!/usr/bin/env python3
"""Call Token Plan image, video, speech, transcription and decision models."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import system_proxy


TOKEN_PLAN_ENV = Path.home() / ".config/copilot-chatgpt/token-plan.env"
MEDIA_CONFIG_FILE = TOKEN_PLAN_ENV.parent / "token-plan-media.json"
COPILOT_TOKEN_FILE = TOKEN_PLAN_ENV.parent / "github-token/access-token"
TOKEN_PLAN_KEY_ENV = "API_GPT_TOKEN_PLAN"
BASE_URL = "https://token-plan.cn-beijing.maas.aliyuncs.com"
IMAGE_URL = BASE_URL + "/api/v1/services/aigc/multimodal-generation/generation"
VIDEO_URL = BASE_URL + "/api/v1/services/aigc/video-generation/video-synthesis"
TASK_URL = BASE_URL + "/api/v1/tasks/"
TTS_URL = BASE_URL + "/api/v1/services/audio/tts/SpeechSynthesizer"
DECISION_URL = BASE_URL + "/compatible-mode/v1/systemone"
MODELS_URL = BASE_URL + "/compatible-mode/v1/models"

DEFAULT_IMAGE_MODEL = "qwen-image-3.0-pro"
DEFAULT_VIDEO_MODEL = "happywan"
DEFAULT_TTS_MODEL = "qwen-audio-3.0-tts-plus"
DEFAULT_TTS_VOICE = "longanhuan_v3.6"
DEFAULT_ASR_MODEL = "qwen-audio-3.0-asr-flash"
DEFAULT_ASR_FORMAT = "mp3"

VOICE_PRESETS = [
    ("龙安灵心 · 知心温暖，女声", "longanlingxin"),
    ("龙安鲁风 · 明亮开朗，男声", "longanlufeng"),
    ("龙安欢 · 女声（默认，已实测）", "longanhuan_v3.6"),
]

DEFAULT_MEDIA_SETTINGS = {
    "image_model": DEFAULT_IMAGE_MODEL,
    "image_size": "",
    "image_count": 1,
    "image_watermark": False,
    "video_model": DEFAULT_VIDEO_MODEL,
    "video_resolution": "",
    "video_ratio": "",
    "video_duration": 0,
    "tts_model": DEFAULT_TTS_MODEL,
    "tts_voice": DEFAULT_TTS_VOICE,
    "tts_format": "mp3",
    "tts_sample_rate": 22050,
    "tts_language": "",
    "output_dir": "",
}

DOCUMENTED_MODELS = {
    "image_generation": [
        "qwen-image-3.0-pro",
        "qwen-image-3.5",
        "wan2.7-image",
        "wan2.7-image-pro",
    ],
    "video_generation": [
        "happyhorse-1.1-t2v",
        "happyhorse-1.1-i2v",
        "happyhorse-1.1-r2v",
        "wan3.0-video",
        "happywan",
    ],
    "speech_synthesis": [DEFAULT_TTS_MODEL],
    "speech_recognition": [DEFAULT_ASR_MODEL],
    "realtime_audio": ["qwen-audio-3.0-realtime-plus"],
    "decision": ["decision-model"],
}
COPILOT_IMAGE_MODELS = ["gpt-image-2.5-flare"]
ALL_IMAGE_MODELS = DOCUMENTED_MODELS["image_generation"] + COPILOT_IMAGE_MODELS

MIME_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/pcm": ".pcm",
    "audio/aac": ".aac",
}
FORMAT_MIME_TYPES = {
    "aac": "audio/aac",
    "amr": "audio/amr",
    "flac": "audio/flac",
    "m4a": "audio/mp4",
    "mp3": "audio/mpeg",
    "ogg": "audio/ogg",
    "opus": "audio/opus",
    "wav": "audio/wav",
    "webm": "audio/webm",
    "pcm": "audio/pcm",
}
IMAGE_EXTENSIONS = {
    "bmp": "image/bmp",
    "gif": "image/gif",
    "jpeg": "image/jpeg",
    "jpg": "image/jpeg",
    "png": "image/png",
    "tif": "image/tiff",
    "tiff": "image/tiff",
    "webp": "image/webp",
}
TTS_FORMATS = {"mp3", "pcm", "wav", "opus"}
TTS_SAMPLE_RATES = {8000, 12000, 16000, 22050, 24000, 44100, 48000}
OPUS_SAMPLE_RATES = {8000, 12000, 16000, 24000, 48000}
ASR_FORMATS = {
    "aac", "amr", "avi", "flac", "flv", "m4a", "mkv", "mov", "mp3",
    "mp4", "mpeg", "ogg", "opus", "wav", "webm", "wma", "wmv",
}
LOCAL_ASR_MAX_BYTES = 7_000_000
MAX_RESPONSE_BYTES = 64 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024 * 1024


class TokenPlanMediaError(RuntimeError):
    """A user-facing error from a Token Plan media operation."""


class TokenPlanAPIError(TokenPlanMediaError):
    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.request_id = request_id

    def __str__(self) -> str:
        details = ["Token Plan API 调用失败"]
        if self.status is not None:
            details.append(f"HTTP {self.status}")
        if self.code:
            details.append(str(self.code))
        text = "（" + "，".join(details) + "）"
        if self.request_id:
            text += f" request_id={self.request_id}"
        detail = str(self.args[0]) if self.args else ""
        if detail:
            text += f"：{detail}"
        return text


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "Unexpected redirect", headers, fp)


def classify_model(model_id: str) -> str:
    name = model_id.strip().lower()
    if "realtime" in name:
        return "realtime_audio"
    if name == "decision-model" or name.startswith("decision-"):
        return "decision"
    if "image" in name:
        return "image_generation"
    if "video" in name or name.startswith(("happyhorse", "happywan")):
        return "video_generation"
    if "tts" in name or "synthes" in name:
        return "speech_synthesis"
    if "asr" in name or "transcri" in name:
        return "speech_recognition"
    return "text"


def settings_voice_value(current_data: str | None, current_text: str) -> str:
    """Resolve editable combo-box text to a voice ID or a user-entered custom voice."""
    data = (current_data or "").strip()
    text = (current_text or "").strip()
    for label, voice_id in VOICE_PRESETS:
        if text == label:
            return voice_id
    if not data:
        return text
    preset_label = next((label for label, voice_id in VOICE_PRESETS if voice_id == data), "")
    if not text or text == preset_label or text == data:
        return data
    return text


def _read_env_value(path: Path, name: str) -> str:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith(name + "="):
                value = line.partition("=")[2].strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                    value = value[1:-1]
                return value
    except OSError:
        pass
    return ""


def api_key() -> str:
    for name in (TOKEN_PLAN_KEY_ENV, "TOKEN_PLAN_API_KEY"):
        value = os.environ.get(name, "").strip()
        if value:
            break
    else:
        value = _read_env_value(TOKEN_PLAN_ENV, TOKEN_PLAN_KEY_ENV)
        if not value:
            value = _read_env_value(TOKEN_PLAN_ENV, "TOKEN_PLAN_API_KEY")
    if not value:
        raise TokenPlanMediaError(
            f"尚未配置 Token Plan API Key。请在 Bridge 中保存 Token Plan Key，"
            f"或设置 {TOKEN_PLAN_KEY_ENV}。"
        )
    if any(character in value for character in "\r\n"):
        raise TokenPlanMediaError("Token Plan API Key 包含非法换行。")
    return value


def load_settings() -> dict[str, Any]:
    """Read saved media defaults, filling missing or invalid values with built-in defaults."""
    data: dict[str, Any] = {}
    try:
        raw = json.loads(MEDIA_CONFIG_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data = raw
    except (OSError, ValueError):
        pass
    settings = dict(DEFAULT_MEDIA_SETTINGS)
    for key in settings:
        if key in data and type(data[key]) is type(settings[key]):
            settings[key] = data[key]
    if isinstance(data.get("tts_voice"), str):
        settings["tts_voice"] = data["tts_voice"].strip()
    if settings["image_model"] not in ALL_IMAGE_MODELS:
        settings["image_model"] = DEFAULT_IMAGE_MODEL
    if settings["video_model"] not in DOCUMENTED_MODELS["video_generation"]:
        settings["video_model"] = DEFAULT_VIDEO_MODEL
    if settings["tts_model"] != DEFAULT_TTS_MODEL:
        settings["tts_model"] = DEFAULT_TTS_MODEL
    if not settings["tts_voice"]:
        settings["tts_voice"] = DEFAULT_TTS_VOICE
    if settings["tts_format"] not in TTS_FORMATS:
        settings["tts_format"] = "mp3"
    if settings["tts_sample_rate"] not in TTS_SAMPLE_RATES:
        settings["tts_sample_rate"] = 22050
    if not isinstance(settings["image_count"], int) or not 1 <= settings["image_count"] <= 6:
        settings["image_count"] = 1
    if not isinstance(settings["video_duration"], int) or (
        settings["video_duration"] != 0 and settings["video_duration"] < 2
    ):
        settings["video_duration"] = 0
    return settings


def save_settings(values: dict[str, Any]) -> dict[str, Any]:
    """Validate and persist media defaults; blank optional values mean 'let the model decide'."""
    settings = load_settings()
    for key in settings:
        if key not in values:
            continue
        value = values[key]
        expected = type(settings[key])
        if key in ("image_size", "video_resolution", "video_ratio", "output_dir", "tts_language"):
            if value is not None and not isinstance(value, str):
                raise TokenPlanMediaError(f"{key} 必须是文本。")
            settings[key] = (value or "").strip()
        elif key in ("image_model", "video_model", "tts_model", "tts_voice", "tts_format"):
            if value is not None and not isinstance(value, str):
                raise TokenPlanMediaError(f"{key} 必须是文本。")
            settings[key] = (value or "").strip()
        elif (
            expected is bool
            and isinstance(value, bool)
        ) or (
            expected is not bool
            and isinstance(value, expected)
            and not isinstance(value, bool)
        ):
            settings[key] = value
        else:
            raise TokenPlanMediaError(f"{key} 的类型无效。")
    if not settings["tts_voice"]:
        settings["tts_voice"] = DEFAULT_TTS_VOICE
    if not settings["image_model"]:
        settings["image_model"] = DEFAULT_IMAGE_MODEL
    if settings["image_model"] not in ALL_IMAGE_MODELS:
        raise TokenPlanMediaError("默认图像模型不在支持的模型列表中。")
    if not settings["video_model"]:
        settings["video_model"] = DEFAULT_VIDEO_MODEL
    if settings["video_model"] not in DOCUMENTED_MODELS["video_generation"]:
        raise TokenPlanMediaError("默认视频模型不在支持的模型列表中。")
    if not settings["tts_model"]:
        settings["tts_model"] = DEFAULT_TTS_MODEL
    if settings["tts_model"] != DEFAULT_TTS_MODEL:
        raise TokenPlanMediaError("当前仅支持 qwen-audio-3.0-tts-plus 语音合成模型。")
    if settings["tts_format"] not in TTS_FORMATS:
        raise TokenPlanMediaError("语音格式必须是 mp3、pcm、wav 或 opus。")
    if settings["tts_format"] == "opus" and settings["tts_sample_rate"] not in OPUS_SAMPLE_RATES:
        raise TokenPlanMediaError("opus 仅支持 8000、12000、16000、24000 或 48000 Hz。")
    if settings["tts_sample_rate"] not in TTS_SAMPLE_RATES:
        raise TokenPlanMediaError("语音采样率不受支持。")
    if not 1 <= settings["image_count"] <= 6:
        raise TokenPlanMediaError("图像数量必须在 1 到 6 之间。")
    if settings["video_duration"] not in (0,) and settings["video_duration"] < 2:
        raise TokenPlanMediaError("视频时长必须是 0（由模型决定）或至少 2 秒。")
    if settings["output_dir"] and any(c in settings["output_dir"] for c in "\r\n"):
        raise TokenPlanMediaError("输出目录不能包含换行。")
    if settings["tts_voice"] and any(c in settings["tts_voice"] for c in "\r\n \t"):
        raise TokenPlanMediaError("音色 ID 不能包含空白或换行。")
    if settings["image_model"] not in ALL_IMAGE_MODELS:
        raise TokenPlanMediaError("默认图像模型不在支持的模型列表中。")
    for key, value in settings.items():
        if isinstance(value, str):
            value = value.strip()
            if any(c in value for c in "\r\n"):
                raise TokenPlanMediaError(f"{key} 不能包含换行。")
            settings[key] = value
    directory = MEDIA_CONFIG_FILE.parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = MEDIA_CONFIG_FILE.with_name(MEDIA_CONFIG_FILE.name + ".part")
    try:
        temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, MEDIA_CONFIG_FILE)
    finally:
        temporary.unlink(missing_ok=True)
    return settings


def _opener(*, follow_redirects: bool = False) -> urllib.request.OpenerDirector:
    system_proxy.apply_to_environ()
    if follow_redirects:
        return urllib.request.build_opener()
    return urllib.request.build_opener(_NoRedirect)


def _copilot_access_token() -> str:
    try:
        value = COPILOT_TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    if not value:
        raise TokenPlanMediaError(
            "GitHub Copilot 尚未授权。请先在 Codex Bridge 的“凭据”页登录 GitHub Copilot。"
        )
    if any(character in value for character in "\r\n"):
        raise TokenPlanMediaError("GitHub Copilot 授权令牌格式无效。")
    return value


def _copilot_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": "Bearer " + token,
        "content-type": "application/json",
        "copilot-integration-id": "vscode-chat",
        "editor-version": "vscode/1.95.0",
        "editor-plugin-version": "copilot-chat/0.26.7",
        "user-agent": "GitHubCopilotChat/0.26.7",
        "openai-intent": "conversation-panel",
        "x-github-api-version": "2025-04-01",
        "x-request-id": str(uuid.uuid4()),
        "x-vscode-user-agent-library-version": "electron-fetch",
    }


def _copilot_api_base(token: str) -> str:
    """Resolve the Copilot API host for the stored login, falling back to the public host."""
    try:
        import litellm.llms.github_copilot.authenticator as authenticator
        import litellm.llms.github_copilot.github_host as github_host
        endpoints = github_host.github_host_endpoints(github_host.shared_login_github_host())
        lookup = authenticator._copilot_api_base_for_token(token, endpoints)
        return (lookup or os.environ.get("GITHUB_COPILOT_API_BASE")
                or endpoints.default_copilot_api_base)
    except Exception:
        return os.environ.get("GITHUB_COPILOT_API_BASE") or "https://api.githubcopilot.com"


def _error_from_body(body: bytes) -> tuple[str, str | None, str | None]:
    text = body.decode("utf-8", "replace").strip()
    code: str | None = None
    message = text[:1000]
    request_id: str | None = None
    try:
        data = json.loads(text)
    except ValueError:
        return message, code, request_id
    if isinstance(data, dict):
        nested = data.get("error")
        source = nested if isinstance(nested, dict) else data
        code_value = source.get("code") or source.get("type")
        message_value = source.get("message")
        request_value = source.get("request_id") or data.get("request_id")
        if isinstance(code_value, str) and code_value:
            code = code_value
        if isinstance(message_value, str) and message_value:
            message = message_value
        if isinstance(request_value, str) and request_value:
            request_id = request_value
    return message, code, request_id


def _api_request(
    method: str,
    url: str,
    payload: dict | None = None,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 120,
) -> dict:
    body = None
    request_headers = {"Accept": "application/json", **(headers or {})}
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    request_headers["Authorization"] = "Bearer " + api_key()
    request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
    try:
        with _opener().open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        try:
            error_body = error.read(MAX_RESPONSE_BYTES + 1)
        except OSError:
            error_body = b""
        message, code, request_id = _error_from_body(error_body)
        raise TokenPlanAPIError(
            message or str(error.reason or "请求失败"),
            status=error.code,
            code=code,
            request_id=request_id,
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        reason = getattr(error, "reason", error)
        raise TokenPlanMediaError(f"无法连接 Token Plan：{reason}") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise TokenPlanMediaError("Token Plan 响应过大，已停止读取。")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise TokenPlanMediaError("Token Plan 返回了无法解析的 JSON 响应。") from None
    if not isinstance(data, dict):
        raise TokenPlanMediaError("Token Plan 返回了无效的响应结构。")
    if data.get("code") and data.get("message") and not any(
        key in data for key in ("output", "answers", "data", "choices")
    ):
        code = data.get("code")
        request_id = data.get("request_id")
        raise TokenPlanAPIError(
            str(data.get("message")),
            code=str(code) if code else None,
            request_id=str(request_id) if request_id else None,
        )
    return data


def _copilot_request(
    method: str,
    path: str,
    payload: dict | None = None,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 600,
) -> dict:
    token = _copilot_access_token()
    request_headers = _copilot_headers(token)
    if headers:
        request_headers.update(headers)
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request_headers["content-type"] = "application/json"
    url = _copilot_api_base(token).rstrip("/") + path
    request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
    try:
        with _opener().open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        try:
            error_body = error.read(MAX_RESPONSE_BYTES + 1)
        except OSError:
            error_body = b""
        message, code, request_id = _error_from_body(error_body)
        raise TokenPlanAPIError(
            message or str(error.reason or "请求失败"),
            status=error.code,
            code=code,
            request_id=request_id,
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        reason = getattr(error, "reason", error)
        raise TokenPlanMediaError(f"无法连接 GitHub Copilot：{reason}") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise TokenPlanMediaError("GitHub Copilot 响应过大，已停止读取。")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise TokenPlanMediaError("GitHub Copilot 返回了无法解析的 JSON 响应。") from None
    if not isinstance(data, dict):
        raise TokenPlanMediaError("GitHub Copilot 返回了无效的响应结构。")
    if isinstance(data.get("error"), dict) and data["error"].get("message"):
        error = data["error"]
        raise TokenPlanAPIError(
            str(error.get("message")),
            code=str(error.get("code") or error.get("type") or "") or None,
        )
    return data


def output_directory(value: str | None = None) -> Path:
    configured = value or os.environ.get("TOKEN_PLAN_MEDIA_DIR") or load_settings().get("output_dir") or ""
    directory = (
        Path(configured).expanduser()
        if configured
        else Path.home() / "Documents/Codex-Bridge/token-plan-media"
    )
    directory = directory.resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def _safe_extension(value: str, fallback: str = ".bin") -> str:
    extension = value.lower()
    if re.fullmatch(r"\.[a-z0-9]{1,8}", extension):
        return extension
    if extension.lstrip(".") in MIME_EXTENSIONS:
        return "." + extension.lstrip(".")
    return fallback


def _new_file_path(directory: Path, prefix: str, extension: str) -> Path:
    safe_prefix = re.sub(r"[^A-Za-z0-9_-]+", "-", prefix).strip("-")[:40] or "output"
    safe_extension = _safe_extension(extension)
    return directory / (
        f"{safe_prefix}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}{safe_extension}"
    )


def _write_bytes(directory: Path, prefix: str, extension: str, data: bytes) -> Path:
    path = _new_file_path(directory, prefix, extension)
    temporary = path.with_name(path.name + ".part")
    try:
        with temporary.open("xb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _extension_from_url(url: str) -> str:
    path = urllib.parse.urlparse(url).path
    return _safe_extension(Path(path).suffix, "")


def _decode_data_url(url: str) -> tuple[str, bytes]:
    header, separator, encoded = url.partition(",")
    if not separator or not header.startswith("data:"):
        raise TokenPlanMediaError("生成结果中的 Data URL 格式无效。")
    mime_type = header[5:].split(";", 1)[0] or "application/octet-stream"
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise TokenPlanMediaError("生成结果中的 Base64 数据无效。") from None
    return mime_type, data


def _save_remote_asset(
    url: str,
    directory: Path,
    prefix: str,
    fallback_extension: str,
) -> dict[str, Any]:
    if url.startswith("data:"):
        mime_type, data = _decode_data_url(url)
        extension = MIME_EXTENSIONS.get(mime_type, _safe_extension(fallback_extension))
        if len(data) > MAX_DOWNLOAD_BYTES:
            raise TokenPlanMediaError("生成结果超过 2 GB，已停止保存。")
        path = _write_bytes(directory, prefix, extension, data)
        return {
            "path": str(path),
            "bytes": len(data),
            "mime_type": mime_type,
        }
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise TokenPlanMediaError("生成结果中的下载地址不是 HTTP(S) URL。")
    request = urllib.request.Request(url, headers={"User-Agent": "Codex-Bridge/1.0"})
    temporary_path: Path | None = None
    try:
        with _opener(follow_redirects=True).open(request, timeout=300) as response:
            mime_type = response.headers.get_content_type()
            extension = MIME_EXTENSIONS.get(
                mime_type,
                _extension_from_url(url) or _safe_extension(fallback_extension),
            )
            path = _new_file_path(directory, prefix, extension)
            temporary_path = path.with_name(path.name + ".part")
            total = 0
            with temporary_path.open("xb") as file:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_DOWNLOAD_BYTES:
                        raise TokenPlanMediaError("生成结果超过 2 GB，已停止下载。")
                    file.write(chunk)
                file.flush()
                os.fsync(file.fileno())
            os.chmod(temporary_path, 0o600)
            os.replace(temporary_path, path)
            temporary_path = None
    except TokenPlanMediaError:
        raise
    except urllib.error.HTTPError as error:
        raise TokenPlanMediaError(
            f"下载生成结果失败：HTTP {error.code} {error.reason}"
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        reason = getattr(error, "reason", error)
        raise TokenPlanMediaError(f"下载生成结果失败：{reason}") from None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return {"path": str(path), "bytes": total, "mime_type": mime_type}


def _local_data_url(
    source: str,
    *,
    kind: str,
    max_bytes: int,
) -> str:
    path = Path(source).expanduser()
    if not path.is_file():
        raise TokenPlanMediaError(f"找不到输入文件：{path}")
    size = path.stat().st_size
    if size > max_bytes:
        raise TokenPlanMediaError(
            f"输入文件 {path.name} 为 {size / 1024 / 1024:.1f} MB，超过 {max_bytes / 1024 / 1024:g} MB 限制。"
        )
    extension = path.suffix.lstrip(".").lower()
    if kind == "image":
        mime_type = IMAGE_EXTENSIONS.get(extension)
    else:
        mime_type = FORMAT_MIME_TYPES.get(extension)
    mime_type = mime_type or mimetypes.guess_type(path.name)[0]
    if not mime_type or not mime_type.startswith(kind + "/"):
        raise TokenPlanMediaError(f"无法识别输入文件的 {kind} 格式：{path}")
    try:
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError as error:
        raise TokenPlanMediaError(f"无法读取输入文件：{error}") from None
    return f"data:{mime_type};base64,{encoded}"


def _reference_value(source: str, *, kind: str, max_bytes: int) -> str:
    value = source.strip()
    if not value:
        raise TokenPlanMediaError("输入媒体地址不能为空。")
    if value.startswith(("http://", "https://", "data:", "oss://")):
        return value
    return _local_data_url(value, kind=kind, max_bytes=max_bytes)


def build_image_payload(
    prompt: str,
    *,
    model: str = DEFAULT_IMAGE_MODEL,
    size: str | None = None,
    n: int | None = None,
    reference_images: list[str] | None = None,
    negative_prompt: str | None = None,
    prompt_extend: bool | None = None,
    thinking_mode: bool | None = None,
    watermark: bool | None = None,
    seed: int | None = None,
) -> dict:
    model = model.strip()
    if not prompt or not prompt.strip():
        raise TokenPlanMediaError("图片描述 prompt 不能为空。")
    if model.startswith("qwen-image"):
        family = "qwen"
    elif model.startswith("wan") and "image" in model:
        family = "wan"
    else:
        raise TokenPlanMediaError(
            "模型不是 Token Plan 图像生成模型；请使用 qwen-image-3.0-pro、"
            "wan2.7-image 或 wan2.7-image-pro。"
        )
    references = list(reference_images or [])
    if family == "wan" and len(references) > 9:
        raise TokenPlanMediaError("wan2.7-image 最多接受 9 张参考图片。")
    if family == "qwen" and len(references) > 10:
        raise TokenPlanMediaError("qwen-image 模型最多接受 10 张参考图片。")
    if family == "wan" and negative_prompt is not None:
        raise TokenPlanMediaError("wan2.7-image 不支持 negative_prompt。")
    if family == "wan" and prompt_extend is not None:
        raise TokenPlanMediaError("wan2.7-image 不支持 prompt_extend。")
    if family == "qwen" and thinking_mode is not None:
        raise TokenPlanMediaError("qwen-image 模型不使用 thinking_mode。")
    if negative_prompt is not None and "3.0" not in model:
        raise TokenPlanMediaError("negative_prompt 仅支持 qwen-image-3.0 系列。")
    if n is not None:
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 6:
            raise TokenPlanMediaError("n 必须是 1 到 6 的整数。")
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 2147483647):
        raise TokenPlanMediaError("seed 必须是 0 到 2147483647 的整数。")
    content: list[dict[str, str]] = []
    for source in references:
        content.append({
            "image": _reference_value(
                source,
                kind="image",
                max_bytes=20 * 1024 * 1024 if family == "wan" else 10 * 1024 * 1024,
            )
        })
    content.append({"text": prompt})
    parameters: dict[str, Any] = {}
    if size is not None:
        parameters["size"] = size
    if n is not None:
        parameters["n"] = n
    if negative_prompt is not None:
        parameters["negative_prompt"] = negative_prompt
    if prompt_extend is not None:
        parameters["prompt_extend"] = prompt_extend
    if thinking_mode is not None:
        parameters["thinking_mode"] = thinking_mode
    if watermark is not None:
        parameters["watermark"] = watermark
    if seed is not None:
        parameters["seed"] = seed
    payload = {
        "model": model,
        "input": {"messages": [{"role": "user", "content": content}]},
    }
    if parameters:
        payload["parameters"] = parameters
    return payload


def _generate_copilot_image(
    model: str,
    prompt: str,
    *,
    size: str | None = None,
    n: int | None = None,
    reference_images: list[str] | None = None,
    quality: str | None = None,
    output_format: str | None = None,
    output_dir: str | None = None,
) -> dict:
    directory = output_directory(output_dir)
    references = list(reference_images or [])
    if references:
        if len(references) > 16:
            raise TokenPlanMediaError("gpt-image 模型最多接受 16 张参考图片。")
        boundary = "----CodexBridge" + uuid.uuid4().hex
        parts: list[bytes] = []

        def field(name: str, value: str) -> None:
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
            )

        field("model", model)
        field("prompt", prompt)
        if size:
            field("size", size)
        if n is not None:
            field("n", str(n))
        if quality:
            field("quality", quality)
        if output_format:
            field("output_format", output_format)
        for index, source in enumerate(references):
            path = Path(source).expanduser()
            if not path.is_file():
                raise TokenPlanMediaError(f"找不到参考图片：{path}")
            extension = path.suffix.lstrip(".").lower()
            mime = IMAGE_EXTENSIONS.get(extension) or mimetypes.guess_type(path.name)[0] or "image/png"
            parts.append(
                (
                    f'--{boundary}\r\nContent-Disposition: form-data; name="image[]"; '
                    f'filename="reference-{index}{path.suffix or ".png"}"\r\nContent-Type: {mime}\r\n\r\n'
                ).encode()
                + path.read_bytes()
                + b"\r\n"
            )
        parts.append(f"--{boundary}--\r\n".encode())
        body = b"".join(parts)
        request = urllib.request.Request(
            _copilot_api_base(_copilot_access_token()).rstrip("/") + "/v1/images/edits",
            data=body,
            headers={
                **_copilot_headers(_copilot_access_token()),
                "content-type": "multipart/form-data; boundary=" + boundary,
            },
            method="POST",
        )
        try:
            with _opener().open(request, timeout=600) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            message, code, request_id = _error_from_body(error.read(MAX_RESPONSE_BYTES + 1))
            raise TokenPlanAPIError(message or str(error.reason), status=error.code, code=code, request_id=request_id) from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise TokenPlanMediaError(f"无法连接 GitHub Copilot：{getattr(error, 'reason', error)}") from None
        try:
            response = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise TokenPlanMediaError("GitHub Copilot 返回了无法解析的 JSON 响应。") from None
    else:
        payload: dict[str, Any] = {"model": model, "prompt": prompt}
        if size:
            payload["size"] = size
        if n is not None:
            payload["n"] = n
        if quality:
            payload["quality"] = quality
        if output_format:
            payload["output_format"] = output_format
        response = _copilot_request("POST", "/v1/images/generations", payload, timeout=600)
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, list) or not data:
        raise TokenPlanMediaError("GitHub Copilot 图像响应中没有图片结果。")
    files = []
    for item in data:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("b64_json"), str):
            image_format = (output_format or "png").lower()
            mime = {
                "png": "image/png",
                "jpeg": "image/jpeg",
                "jpg": "image/jpeg",
                "webp": "image/webp",
            }.get(image_format, "image/" + image_format)
            extension = _safe_extension("." + image_format)
            try:
                raw_image = base64.b64decode(item["b64_json"], validate=True)
            except ValueError:
                raise TokenPlanMediaError("GitHub Copilot 返回的图片 Base64 数据无效。") from None
            files.append({
                "path": str(_write_bytes(directory, "image", extension, raw_image)),
                "bytes": len(raw_image),
                "mime_type": mime,
            })
        elif isinstance(item.get("url"), str):
            files.append(_save_remote_asset(item["url"], directory, "image", ".png"))
    if not files:
        raise TokenPlanMediaError("GitHub Copilot 图像响应中没有可保存的图片。")
    return {
        "ok": True,
        "model": model,
        "files": files,
        "usage": response.get("usage") or {},
        "request_id": response.get("request_id"),
    }


def generate_image(**options: Any) -> dict:
    settings = load_settings()
    model = str(options.pop("model", None) or settings["image_model"])
    size = options.pop("size", None) or settings["image_size"] or None
    n = options.pop("n", None)
    if n is None:
        n = settings["image_count"]
    watermark = options.pop("watermark", None)
    if watermark is None:
        watermark = settings["image_watermark"]
    directory = output_directory(options.pop("output_dir", None))
    if model in COPILOT_IMAGE_MODELS:
        if watermark:
            raise TokenPlanMediaError("GitHub Copilot 图像模型不支持 watermark 参数。")
        prompt = str(options.pop("prompt", "")).strip()
        if not prompt:
            raise TokenPlanMediaError("图片描述 prompt 不能为空。")
        quality = options.pop("quality", None)
        output_format = options.pop("output_format", None)
        for name in ("negative_prompt", "prompt_extend", "thinking_mode", "seed"):
            options.pop(name, None)
        return _generate_copilot_image(
            model,
            prompt,
            size=size,
            n=n,
            reference_images=options.pop("reference_images", None),
            quality=quality,
            output_format=output_format,
            output_dir=str(directory),
        )
    payload = build_image_payload(model=model, size=size, n=n, watermark=watermark, **options)
    response = _api_request("POST", IMAGE_URL, payload, timeout=600)
    output = response.get("output")
    if not isinstance(output, dict):
        raise TokenPlanMediaError("图像生成响应缺少 output。")
    choices = output.get("choices") or []
    urls: list[str] = []
    for choice in choices if isinstance(choices, list) else []:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message")
        if not isinstance(message, dict):
            continue
        for item in message.get("content") or []:
            if isinstance(item, dict) and isinstance(item.get("image"), str):
                urls.append(item["image"])
    if not urls:
        message = output.get("message") or response.get("message") or "响应中没有图片结果"
        raise TokenPlanMediaError(str(message))
    files = [
        _save_remote_asset(url, directory, "image", ".png")
        for url in urls
    ]
    return {
        "ok": True,
        "model": model,
        "files": files,
        "usage": response.get("usage") or {},
        "request_id": response.get("request_id"),
    }


def build_video_payload(
    *,
    prompt: str | None = None,
    model: str = DEFAULT_VIDEO_MODEL,
    media: list[dict[str, str]] | None = None,
    resolution: str | None = None,
    ratio: str | None = None,
    duration: int | None = None,
    audio: bool | None = None,
    watermark: bool | None = None,
    seed: int | None = None,
    prompt_extend: bool | None = None,
    reference_task_type: str | None = None,
) -> dict:
    model = model.strip()
    if not any(token in model.lower() for token in ("video", "happyhorse", "happywan")):
        raise TokenPlanMediaError(
            "模型不是 Token Plan 视频生成模型；例如 happyhorse-1.1-t2v、"
            "wan3.0-video 或 happywan。"
        )
    if not prompt and not media:
        raise TokenPlanMediaError("视频生成的 prompt 与 media 至少需要提供一项。")
    inputs: dict[str, Any] = {}
    if prompt:
        inputs["prompt"] = prompt
    normalized_media: list[dict[str, str]] = []
    for item in media or []:
        if not isinstance(item, dict):
            raise TokenPlanMediaError("media 的每一项都必须是对象。")
        media_type = str(item.get("type") or "").strip()
        source = str(item.get("url") or "").strip()
        if media_type not in {
            "first_frame", "last_frame", "reference_image", "reference_video",
            "reference_audio", "file", "link",
        }:
            raise TokenPlanMediaError(f"不支持的视频 media.type：{media_type!r}")
        if not source:
            raise TokenPlanMediaError("视频 media.url 不能为空。")
        if media_type in {"first_frame", "last_frame", "reference_image"}:
            value = _reference_value(source, kind="image", max_bytes=30 * 1024 * 1024)
        elif media_type == "reference_audio":
            if source.startswith(("http://", "https://", "data:", "oss://")):
                value = source
            elif "happywan" in model.lower():
                value = _local_data_url(source, kind="audio", max_bytes=15 * 1024 * 1024)
            else:
                raise TokenPlanMediaError(
                    f"{model} 的本地参考音频需要公网 URL；当前模型不支持本地音频 Base64。"
                )
        else:
            if not source.startswith(("http://", "https://", "oss://")):
                raise TokenPlanMediaError(
                    f"媒体类型 {media_type} 需要公网 HTTP(S) URL 或 oss:// 临时地址。"
                )
            value = source
        normalized_media.append({"type": media_type, "url": value})
    if normalized_media:
        inputs["media"] = normalized_media
    parameters: dict[str, Any] = {}
    for name, value in (
        ("resolution", resolution),
        ("ratio", ratio),
        ("duration", duration),
        ("audio", audio),
        ("watermark", watermark),
        ("seed", seed),
        ("prompt_extend", prompt_extend),
        ("reference_task_type", reference_task_type),
    ):
        if value is not None:
            parameters[name] = value
    if duration is not None and (
        isinstance(duration, bool)
        or not isinstance(duration, int)
        or (duration != -1 and duration < 2)
    ):
        raise TokenPlanMediaError("duration 必须是 -1（智能时长）或至少 2 秒的整数。")
    payload: dict[str, Any] = {"model": model, "input": inputs}
    if parameters:
        payload["parameters"] = parameters
    return payload


def submit_video(**options: Any) -> dict:
    settings = load_settings()
    model = str(options.pop("model", None) or settings["video_model"])
    resolution = options.pop("resolution", None) or settings["video_resolution"] or None
    ratio = options.pop("ratio", None) or settings["video_ratio"] or None
    duration = options.pop("duration", None)
    if duration is None and settings["video_duration"]:
        duration = settings["video_duration"]
    payload = build_video_payload(
        model=model, resolution=resolution, ratio=ratio, duration=duration, **options
    )
    response = _api_request(
        "POST",
        VIDEO_URL,
        payload,
        headers={"X-DashScope-Async": "enable"},
        timeout=120,
    )
    output = response.get("output")
    task_id = output.get("task_id") if isinstance(output, dict) else None
    if not isinstance(task_id, str) or not task_id:
        raise TokenPlanMediaError("视频任务提交成功但响应中没有 task_id。")
    return {
        "ok": True,
        "completed": False,
        "model": model,
        "task_id": task_id,
        "status": str(output.get("task_status") or "PENDING").upper(),
        "request_id": response.get("request_id"),
    }


def _query_video_task(task_id: str) -> dict:
    return _api_request("GET", TASK_URL + urllib.parse.quote(task_id, safe=""), timeout=60)


def get_video_task(
    task_id: str,
    *,
    wait_seconds: int = 0,
    download: bool = True,
    output_dir: str | None = None,
) -> dict:
    if output_dir is None:
        output_dir = load_settings().get("output_dir") or None
    task_id = task_id.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", task_id):
        raise TokenPlanMediaError("task_id 格式无效。")
    if isinstance(wait_seconds, bool) or not isinstance(wait_seconds, (int, float)):
        raise TokenPlanMediaError("wait_seconds 必须是数字。")
    wait_seconds = max(0, min(int(wait_seconds), 120))
    deadline = time.monotonic() + wait_seconds
    terminal_failure = {"FAILED", "CANCELED", "UNKNOWN", "CANCELLED", "EXPIRED"}
    while True:
        response = _query_video_task(task_id)
        output = response.get("output")
        output = output if isinstance(output, dict) else {}
        status = str(output.get("task_status") or response.get("task_status") or "UNKNOWN").upper()
        if status == "SUCCEEDED":
            video_url = output.get("video_url")
            if not isinstance(video_url, str) or not video_url:
                raise TokenPlanMediaError("视频任务已完成，但响应中没有 video_url。")
            result: dict[str, Any] = {
                "ok": True,
                "completed": True,
                "task_id": task_id,
                "status": status,
                "usage": response.get("usage") or {},
                "request_id": response.get("request_id"),
            }
            if download:
                result["files"] = [
                    _save_remote_asset(
                        video_url,
                        output_directory(output_dir),
                        "video-" + task_id[:8],
                        ".mp4",
                    )
                ]
            return result
        if status in terminal_failure:
            return {
                "ok": False,
                "completed": True,
                "task_id": task_id,
                "status": status,
                "error": str(
                    output.get("message")
                    or output.get("code")
                    or response.get("message")
                    or "视频任务未成功完成"
                ),
                "request_id": response.get("request_id"),
            }
        now = time.monotonic()
        if now >= deadline:
            return {
                "ok": True,
                "completed": False,
                "task_id": task_id,
                "status": status,
                "request_id": response.get("request_id"),
            }
        time.sleep(min(5.0, max(0.0, deadline - now)))


def build_speech_payload(
    text: str,
    *,
    model: str = DEFAULT_TTS_MODEL,
    voice: str = DEFAULT_TTS_VOICE,
    format: str = "mp3",
    sample_rate: int = 22050,
    language_hints: list[str] | None = None,
) -> dict:
    model = model.strip()
    if not text or not text.strip():
        raise TokenPlanMediaError("待合成文本不能为空。")
    if "tts" not in model.lower():
        raise TokenPlanMediaError("模型不是 Token Plan 语音合成模型。")
    if not voice or not voice.strip():
        raise TokenPlanMediaError("voice 不能为空。")
    audio_format = format.strip().lower()
    if audio_format not in TTS_FORMATS:
        raise TokenPlanMediaError("format 必须是 mp3、pcm、wav 或 opus。")
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) or sample_rate not in TTS_SAMPLE_RATES:
        raise TokenPlanMediaError("sample_rate 不受支持。")
    if audio_format == "opus" and sample_rate not in OPUS_SAMPLE_RATES:
        raise TokenPlanMediaError("opus 仅支持 8000、12000、16000、24000 或 48000 Hz。")
    inputs: dict[str, Any] = {
        "text": text,
        "voice": voice,
        "format": audio_format,
        "sample_rate": sample_rate,
    }
    if language_hints:
        if not isinstance(language_hints, list) or not all(isinstance(item, str) for item in language_hints):
            raise TokenPlanMediaError("language_hints 必须是字符串数组。")
        inputs["language_hints"] = language_hints
    return {"model": model, "input": inputs}


def synthesize_speech(
    text: str,
    *,
    model: str | None = None,
    voice: str | None = None,
    format: str | None = None,
    sample_rate: int | None = None,
    language_hints: list[str] | None = None,
    output_dir: str | None = None,
) -> dict:
    settings = load_settings()
    model = model or settings["tts_model"]
    voice = voice or settings["tts_voice"]
    format = format or settings["tts_format"]
    sample_rate = sample_rate if sample_rate is not None else settings["tts_sample_rate"]
    if language_hints is None and settings["tts_language"]:
        language_hints = [settings["tts_language"]]
    payload = build_speech_payload(
        text,
        model=model,
        voice=voice,
        format=format,
        sample_rate=sample_rate,
        language_hints=language_hints,
    )
    response = _api_request("POST", TTS_URL, payload, timeout=300)
    output = response.get("output")
    audio = output.get("audio") if isinstance(output, dict) else None
    if not isinstance(audio, dict):
        raise TokenPlanMediaError("语音合成响应缺少 output.audio。")
    url = audio.get("url")
    data = audio.get("data")
    if isinstance(url, str) and url:
        saved = _save_remote_asset(
            url, output_directory(output_dir), "speech", "." + format.lower()
        )
    elif isinstance(data, str) and data:
        encoded = data.partition(",")[2] if data.startswith("data:") else data
        try:
            raw = base64.b64decode(encoded)
        except ValueError:
            raise TokenPlanMediaError("语音合成响应中的 Base64 音频无效。") from None
        path = _write_bytes(
            output_directory(output_dir), "speech", "." + format.lower(), raw
        )
        saved = {
            "path": str(path),
            "bytes": len(raw),
            "mime_type": FORMAT_MIME_TYPES.get(format.lower(), "application/octet-stream"),
        }
    else:
        raise TokenPlanMediaError("语音合成响应中没有音频 URL 或音频数据。")
    return {
        "ok": True,
        "model": model,
        "voice": voice,
        "format": format.lower(),
        "files": [saved],
        "expires_at": audio.get("expires_at"),
        "usage": response.get("usage") or {},
        "request_id": response.get("request_id"),
    }


def _audio_format_from_url(url: str) -> str | None:
    path = urllib.parse.urlparse(url).path
    suffix = Path(path).suffix.lstrip(".").lower()
    return suffix if suffix in ASR_FORMATS else None


def build_asr_payload(
    audio: str,
    *,
    model: str = DEFAULT_ASR_MODEL,
    format: str | None = None,
    sample_rate: int | None = None,
    language_hints: list[str] | None = None,
) -> dict:
    model = model.strip()
    if "asr" not in model.lower():
        raise TokenPlanMediaError("模型不是 Token Plan 语音识别模型。")
    source = audio.strip()
    if not source:
        raise TokenPlanMediaError("audio 不能为空。")
    if source.startswith(("http://", "https://")):
        audio_format = (format or _audio_format_from_url(source) or "").lower()
        if not audio_format:
            raise TokenPlanMediaError("音频 URL 无法判断格式，请显式提供 format。")
        audio_value = source
    else:
        path = Path(source).expanduser()
        if not path.is_file():
            raise TokenPlanMediaError(f"找不到音频文件：{path}")
        audio_format = (format or path.suffix.lstrip(".")).lower()
        if not audio_format:
            raise TokenPlanMediaError("无法判断音频格式，请提供 format。")
        if audio_format not in ASR_FORMATS:
            raise TokenPlanMediaError(f"不支持音频格式：{audio_format}")
        size = path.stat().st_size
        if size > LOCAL_ASR_MAX_BYTES:
            raise TokenPlanMediaError(
                f"本地音频为 {size / 1024 / 1024:.1f} MB；Base64 上传限制为约 7 MB 原始文件，"
                "请先压缩或改用公网 URL。"
            )
        try:
            encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        except OSError as error:
            raise TokenPlanMediaError(f"无法读取音频文件：{error}") from None
        mime_type = FORMAT_MIME_TYPES.get(audio_format, f"audio/{audio_format}")
        audio_value = f"data:{mime_type};base64,{encoded}"
    if audio_format not in ASR_FORMATS:
        raise TokenPlanMediaError(f"不支持音频格式：{audio_format}")
    parameters: dict[str, Any] = {"format": audio_format}
    if sample_rate is not None:
        if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) or sample_rate <= 0:
            raise TokenPlanMediaError("sample_rate 必须是正整数。")
        parameters["sample_rate"] = str(sample_rate)
    if language_hints is not None:
        if (
            not isinstance(language_hints, list)
            or not all(isinstance(item, str) for item in language_hints)
            or len(language_hints) > 4
        ):
            raise TokenPlanMediaError("language_hints 必须是最多包含 4 项的字符串数组。")
        parameters["language_hints"] = language_hints
    return {
        "model": model,
        "input": {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_audio", "input_audio": {"data": audio_value}}
                    ],
                }
            ]
        },
        "parameters": parameters,
    }


def transcribe_audio(
    audio: str,
    *,
    model: str = DEFAULT_ASR_MODEL,
    format: str | None = None,
    sample_rate: int | None = None,
    language_hints: list[str] | None = None,
) -> dict:
    payload = build_asr_payload(
        audio,
        model=model,
        format=format,
        sample_rate=sample_rate,
        language_hints=language_hints,
    )
    response = _api_request(
        "POST",
        IMAGE_URL,
        payload,
        headers={"X-DashScope-SSE": "disable"},
        timeout=600,
    )
    output = response.get("output")
    output = output if isinstance(output, dict) else {}
    text = output.get("text")
    sentence = output.get("sentence")
    sentences = output.get("sentences")
    if not isinstance(text, str):
        if isinstance(sentence, dict) and isinstance(sentence.get("text"), str):
            text = sentence["text"]
        elif isinstance(sentences, list):
            text = "".join(
                str(item.get("text") or "")
                for item in sentences
                if isinstance(item, dict)
            )
        else:
            text = response.get("text") if isinstance(response.get("text"), str) else ""
    return {
        "ok": True,
        "model": model,
        "text": text,
        "sentence": sentence,
        "sentences": sentences,
        "usage": response.get("usage") or {},
        "request_id": response.get("request_id"),
    }


def decide(
    state: Any,
    questions: dict,
    *,
    images: list[str] | None = None,
    model: str = "decision-model",
) -> dict:
    if not isinstance(questions, dict) or not questions:
        raise TokenPlanMediaError("questions 必须是非空对象。")
    payload: dict[str, Any] = {
        "model": model,
        "state": state,
        "questions": questions,
    }
    normalized = [
        _reference_value(source, kind="image", max_bytes=10 * 1024 * 1024)
        for source in (images or [])
    ]
    if len(normalized) == 1:
        payload["image"] = {"url": normalized[0]}
    elif normalized:
        payload["images"] = [{"url": value} for value in normalized]
    response = _api_request("POST", DECISION_URL, payload, timeout=120)
    return {
        "ok": True,
        "model": model,
        "answers": response.get("answers") or {},
        "legend": response.get("legend"),
        "usage": response.get("usage") or {},
        "request_id": response.get("request_id"),
        "latency_ms": response.get("latency_ms"),
    }


def list_media_models() -> dict:
    response = _api_request("GET", MODELS_URL, timeout=30)
    items = response.get("data")
    if not isinstance(items, list):
        raise TokenPlanMediaError("Token Plan /models 响应无效。")
    groups: dict[str, list[str]] = {}
    account_models: list[str] = []
    for item in items:
        model_id = item.get("id") if isinstance(item, dict) else item
        if not isinstance(model_id, str) or not model_id:
            continue
        account_models.append(model_id)
        groups.setdefault(classify_model(model_id), []).append(model_id)
    return {
        "ok": True,
        "account_models": account_models,
        "groups": groups,
        "documented_models": DOCUMENTED_MODELS,
    }
