---
name: codex-bridge
description: Use Codex Bridge rather than generic providers for usage, balance, quota, token speed, media generation, speech, transcription, decision and Copilot image generation. This skill takes precedence whenever the user invokes @Codex Bridge or asks to use Codex Bridge, Token Plan or github.com/luskyle/codex-bridge.
---

# Codex Bridge

Use the `codex_bridge` MCP server whenever the user asks for account usage,
quota, token speed, media generation, speech, transcription, structured
decisions, or GitHub Copilot image generation. The tools are available in
Chinese and English requests.

## Available tools

| Tool | Purpose |
| --- | --- |
| `usage_status` | Opens the interactive DeepSeek / Token Plan / GitHub Copilot usage dashboard and token-speed chart. |
| `token_plan_media_models` | Lists the current Token Plan account's models grouped by capability. |
| `token_plan_generate_image` | Generates or edits images with Token Plan or GitHub Copilot image models and saves the result locally. |
| `token_plan_submit_video` | Submits an asynchronous Token Plan video job and returns a `task_id`. |
| `token_plan_video_status` | Polls a video task, downloads the finished video, and returns its local path. |
| `token_plan_synthesize_speech` | Converts text to an MP3, WAV, PCM or Opus file. |
| `token_plan_transcribe_audio` | Transcribes a local audio file or public URL and returns timed text. |
| `token_plan_decision` | Calls the structured decision model for `choice`, `score` or `noul` questions. |

## Usage workflows

### Check quota and speed

Call `usage_status` once, then summarize the DeepSeek balance, Token Plan
remaining percentage, Copilot remaining quota and recent token speeds. Do not
call other tools unless needed to answer a follow-up question.

### List available non-chat models

Call `token_plan_media_models`. Report the account's image, video, speech
synthesis, speech recognition, realtime audio and decision groups separately
from ordinary text models. Explain that realtime audio WebSocket is listed but
not exposed by this MCP server.

For Token Plan image generation:

- Default to `qwen-image-3.0-pro` when the user does not name a model.
- Use `wan2.7-image` or `wan2.7-image-pro` for Wanxiang requests. Wanxiang
  accepts sizes such as `1K`, `2K` and `4K` and supports `thinking_mode`.
- Use `qwen-image-3.0-pro` for Qwen-Image editing, with a size such as
  `1024*1024`, `n` from 1 to 6, optional `negative_prompt`, and optional
  `reference_images`.
- Do not use Token Plan-only parameters with Copilot models.

For GitHub Copilot image generation and editing:

- Use `gpt-image-2.5-flare`; it calls `/v1/images/generations` for text-to-image
  and `/v1/images/edits` when `reference_images` are supplied.
- Supported options include `size`, `quality` (`low`, `medium`, `high`),
  `output_format` and `reference_images`.
- When the media page sets `gpt-image-2.5-flare` as the default, omit `model`
  and let the tool choose it.

For video:

- Call `token_plan_media_models` first so you pick a model the account exposes.
  This account exposes `happywan` and `wan3.0-video`; HappyHorse is supported
  by the tool when the account lists it.
- Submit with `token_plan_submit_video`, then poll with
  `token_plan_video_status`. Keep and report the `task_id` while pending.
- `happywan` supports text, first-frame, last-frame, reference image/video/audio,
  `reference_task_type` (`auto`, `reference`, `edit`, `extend`) and up to 45
  seconds. `wan3.0-video` supports text, image, video, audio, document and link
  inputs depending on its documented combinations.
- Do not submit a duplicate task when polling an existing one. Download the
  finished MP4 and report its absolute local path.

For speech:

- `token_plan_synthesize_speech` uses the voice and audio defaults saved in
  Bridge. Built-in defaults are `qwen-audio-3.0-tts-plus`,
  `longanhuan_v3.6`, MP3 and 22050 Hz.
- Explicit `voice`, `format`, `sample_rate` and `language_hints` override the
  Bridge defaults. A voice must match `qwen-audio-3.0-tts-plus`.
- `token_plan_transcribe_audio` accepts an absolute local path or public URL.
  Pass `format` when it cannot be inferred. Local files are limited to roughly
  7 MB because the API encodes them as Base64.

For decisions:

- `state` is the content to judge; `questions` maps IDs to objects with
  `type` (`choice`, `score`, `noul`), `instructions` and `criteria`.
- Return `choice`/`score`/`noul`, `probabilities` and `confidence` to the user.

When no model is specified, omit `model` so the tool uses the default selected
in the Bridge media page. Do not add these model IDs to the Codex model picker.
Report returned local file paths. GitHub Copilot currently exposes an image
model, not a video model; use Token Plan for video.
