#!/usr/bin/env python3
"""Codex MCP server for Alibaba Cloud Token Plan media models."""

from __future__ import annotations

import json
import sys
from typing import Any, Callable

import token_plan_media as media


TOOL_DEFINITIONS = [
    {
        "name": "token_plan_media_models",
        "title": "查看 Token Plan 媒体模型",
        "description": (
            "List the current Token Plan account's models, grouped into image generation, "
            "video generation, speech synthesis, speech recognition, realtime audio, decision "
            "and ordinary text models. Also includes the documented media model IDs. "
            "Call this first when the user asks which non-reasoning models Token Plan provides."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "token_plan_generate_image",
        "title": "调用 Token Plan 或 GitHub Copilot 生成图片",
        "description": (
            "Generate or edit images using Alibaba Cloud Token Plan's native image model "
            "API (Qwen-Image or Wanxiang) or GitHub Copilot's image API (gpt-image). "
            "Saves the generated image(s) locally and returns their absolute file paths. "
            "Use this when the user asks to draw, design or edit an image with Token Plan "
            "or GitHub Copilot image models."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "Detailed Chinese or English description of the desired image, or editing instruction.",
                },
                "model": {
                    "type": "string",
                    "description": "Image model ID. Default: the model configured in Codex Bridge (built-in default qwen-image-3.0-pro). Token Plan: qwen-image-3.0-pro, wan2.7-image, wan2.7-image-pro; GitHub Copilot: gpt-image-2.5-flare.",
                },
                "size": {
                    "type": "string",
                    "description": "Output size. Default: the size configured in Codex Bridge, or model auto-selection if blank. Qwen: e.g. 1024*1024. Wanxiang: 1K / 2K / 4K.",
                },
                "n": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 6,
                    "description": "Number of images. Default: the count configured in Codex Bridge. Cost scales with the generated count.",
                },
                "reference_images": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional reference image URLs, data URLs or absolute local file paths for image-to-image/editing.",
                },
                "quality": {
                    "type": "string",
                    "description": "Optional GitHub Copilot gpt-image quality, for example low, medium or high.",
                },
                "output_format": {
                    "type": "string",
                    "description": "Optional GitHub Copilot gpt-image output format, for example png or jpeg.",
                },
                "negative_prompt": {
                    "type": "string",
                    "description": "Qwen-Image 3.0 only: content to avoid in the image.",
                },
                "prompt_extend": {
                    "type": "boolean",
                    "description": "Qwen-Image only: whether to let the model optimize the prompt.",
                },
                "thinking_mode": {
                    "type": "boolean",
                    "description": "Wanxiang only: enable or disable the slower thinking mode.",
                },
                "watermark": {"type": "boolean", "description": "Whether to add a visible watermark. Default: the setting configured in Codex Bridge."},
                "seed": {"type": "integer", "minimum": 0, "maximum": 2147483647},
                "output_dir": {
                    "type": "string",
                    "description": "Optional output folder. Defaults to ~/Documents/Codex-Bridge/token-plan-media.",
                },
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "token_plan_submit_video",
        "title": "提交 Token Plan 视频任务",
        "description": (
            "Submit an asynchronous Token Plan video generation job with HappyHorse, "
            "Wan 3.0 or HappyWan. Returns task_id immediately. This starts a billable video "
            "generation job; then poll it with token_plan_video_status until completed. "
            "Supports text-to-video, first/last-frame, reference image/video/audio, edit and "
            "extend depending on the model."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Video description. Required for pure text-to-video."},
                "model": {
                    "type": "string",
                    "description": "Video model ID. Default: the model configured in Codex Bridge (built-in default happywan). Others include wan3.0-video, happyhorse-1.1-t2v, happyhorse-1.1-i2v and happyhorse-1.1-r2v. Prefer IDs listed by token_plan_media_models for this account.",
                },
                "media": {
                    "type": "array",
                    "description": (
                        "Optional media references, each {type, url}. Types: first_frame, last_frame, "
                        "reference_image, reference_video, reference_audio (plus file/link for wan3.0-video). "
                        "Images may be URLs, data URLs or absolute local paths; reference audio may be a "
                        "local path only for happywan; other media need a public URL. Model-specific size and "
                        "combination limits apply."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string"},
                            "url": {"type": "string"},
                        },
                        "required": ["type", "url"],
                        "additionalProperties": False,
                    },
                },
                "resolution": {"type": "string", "description": "Resolution tier, usually 480P, 720P or 1080P; model-specific limits apply. Default: the setting configured in Codex Bridge."},
                "ratio": {"type": "string", "description": "Aspect ratio such as 16:9, 9:16, 1:1 or adaptive; model-specific values apply. Default: the setting configured in Codex Bridge."},
                "duration": {"type": "integer", "description": "Duration in seconds. Use -1 for smart duration where supported. Default: the setting configured in Codex Bridge."},
                "audio": {"type": "boolean", "description": "Whether the output video should include audio."},
                "watermark": {"type": "boolean", "description": "Whether to add a visible watermark."},
                "seed": {"type": "integer"},
                "prompt_extend": {"type": "boolean", "description": "Whether to let the model rewrite the prompt."},
                "reference_task_type": {
                    "type": "string",
                    "enum": ["auto", "reference", "edit", "extend"],
                    "description": "HappyWan task mode. Use auto for text-to-video and image-to-video.",
                },
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "token_plan_video_status",
        "title": "查询 Token Plan 视频任务",
        "description": (
            "Query a Token Plan video task. When it has SUCCEEDED, download the video to "
            "local storage and return the absolute file path. When still pending or running, "
            "returns status and task_id so you can poll again. wait_seconds lets this call "
            "wait up to 120 seconds. Generation typically takes one to several minutes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "The task_id returned by token_plan_submit_video."},
                "wait_seconds": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 120,
                    "description": "Seconds to wait for completion before returning. Default 0. Max 120.",
                },
                "download": {"type": "boolean", "description": "Download and save the video on success. Default true."},
                "output_dir": {
                    "type": "string",
                    "description": "Optional output folder. Defaults to the output folder configured in Codex Bridge, or ~/Documents/Codex-Bridge/token-plan-media.",
                },
            },
            "required": ["task_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    },
    {
        "name": "token_plan_synthesize_speech",
        "title": "调用 Token Plan 语音合成",
        "description": (
            "Turn text into speech with Token Plan qwen-audio-3.0-tts-plus. Saves the audio "
            "file locally and returns its absolute path. The default voice is longanhuan_v3.6."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to read aloud."},
                "model": {"type": "string", "description": "TTS model ID. Default: qwen-audio-3.0-tts-plus."},
                "voice": {
                    "type": "string",
                    "description": "Voice ID. Default: the voice configured in Codex Bridge (built-in default longanhuan_v3.6). System and custom voice IDs are accepted.",
                },
                "format": {"type": "string", "enum": ["mp3", "pcm", "wav", "opus"], "description": "Audio format. Default: the format configured in Codex Bridge (mp3)."},
                "sample_rate": {"type": "integer", "description": "Audio sample rate in Hz. Default: the rate configured in Codex Bridge (22050)."},
                "language_hints": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional language hint such as ['zh'] or ['en'].",
                },
                "output_dir": {
                    "type": "string",
                    "description": "Optional output folder. Defaults to ~/Documents/Codex-Bridge/token-plan-media.",
                },
            },
            "required": ["text"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "token_plan_transcribe_audio",
        "title": "调用 Token Plan 语音识别",
        "description": (
            "Transcribe a local audio file or public HTTP(S) audio URL with Token Plan "
            "qwen-audio-3.0-asr-flash. Returns recognized text, sentence/word timing when "
            "provided, and usage. Local upload supports roughly 7 MB original audio because "
            "the API limit is 10 MB after Base64 encoding; URL audio can be larger. Audio must be at most 5 minutes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "audio": {"type": "string", "description": "Absolute local audio path or public HTTP(S) URL."},
                "model": {"type": "string", "description": "ASR model ID. Default: qwen-audio-3.0-asr-flash."},
                "format": {"type": "string", "description": "Audio container/codec format such as wav, mp3 or opus; optional when inferable."},
                "sample_rate": {"type": "integer", "description": "Actual audio sample rate in Hz, if known."},
                "language_hints": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Up to four language hints such as ['zh', 'en'].",
                },
            },
            "required": ["audio"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "token_plan_decision",
        "title": "调用 Token Plan 决策模型",
        "description": (
            "Call the structured decision-model for classification, scoring or probability "
            "judgments. questions is a map of question IDs to {type, instructions, criteria}; "
            "type is choice, score or noul. Returns answers with choice/score/noul, probabilities and confidence."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "state": {
                    "description": "Content to judge: string, object or array.",
                    "anyOf": [{"type": "string"}, {"type": "object"}, {"type": "array"}],
                },
                "questions": {
                    "type": "object",
                    "description": "Question map. Each value has type (choice/score/noul), instructions and criteria.",
                },
                "images": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional image URLs, data URLs or absolute local paths (max 16 per request).",
                },
                "model": {"type": "string", "description": "Default: decision-model."},
            },
            "required": ["state", "questions"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
]


def _callable_tools() -> dict[str, Callable[..., dict]]:
    return {
        "token_plan_media_models": media.list_media_models,
        "token_plan_generate_image": media.generate_image,
        "token_plan_submit_video": media.submit_video,
        "token_plan_video_status": media.get_video_task,
        "token_plan_synthesize_speech": media.synthesize_speech,
        "token_plan_transcribe_audio": media.transcribe_audio,
        "token_plan_decision": media.decide,
    }


def _tool_result(data: dict) -> dict:
    result = {
        "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
        "structuredContent": data,
    }
    if data.get("ok") is False:
        result["isError"] = True
    return result


def _error_result(message: str, *, code: str | None = None, status: int | None = None) -> dict:
    data: dict[str, Any] = {"ok": False, "error": message}
    if code:
        data["code"] = code
    if status is not None:
        data["status"] = status
    return {
        "content": [{"type": "text", "text": message}],
        "structuredContent": data,
        "isError": True,
    }


def call_tool(name: str, arguments: dict | None) -> dict:
    if not isinstance(arguments, dict):
        raise ValueError("tool arguments must be an object")
    tool = _callable_tools().get(name)
    if tool is None:
        raise ValueError(f"unknown tool: {name}")
    try:
        return _tool_result(tool(**arguments))
    except media.TokenPlanAPIError as error:
        return _error_result(
            str(error),
            code=error.code,
            status=error.status,
        )
    except media.TokenPlanMediaError as error:
        return _error_result(str(error))
    except (TypeError, ValueError) as error:
        return _error_result(f"工具参数无效：{error}")


def respond(method: str, params: dict):
    if method == "initialize":
        return {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "token-plan-media", "version": "1.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOL_DEFINITIONS}
    if method == "tools/call":
        return call_tool(str(params.get("name") or ""), params.get("arguments") or {})
    if method == "resources/list":
        return {"resources": []}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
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
            print(f"token-plan-media error: {error}", file=sys.stderr, flush=True)
            reply["error"] = {"code": -32603, "message": "Internal error"}
        print(json.dumps(reply, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
