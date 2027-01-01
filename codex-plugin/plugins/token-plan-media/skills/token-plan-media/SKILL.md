---
name: token-plan-media
description: Generate images and videos and synthesize or transcribe audio with Alibaba Cloud Token Plan media models. Use when the user asks to draw or edit an image, generate a video, read text aloud, transcribe audio, or explicitly mentions Token Plan media models such as wan2.7-image, wan3.0-video, happywan, happyhorse, qwen-image or qwen-audio.
---

# Token Plan Media

Use the `token_plan_media` MCP tools to call Token Plan's native media APIs. These
models are not conversational models and are not added to Codex's model picker.

Route the request by capability:

- Image generation or editing: call `token_plan_generate_image`. Default to
  `qwen-image-3.0-pro`; use `wan2.7-image` or `wan2.7-image-pro` when the user asks
  for Wanxiang or when its parameters fit better. Pass local reference images by
  absolute path.
- Video generation: call `token_plan_media_models` first so you choose an ID that
  this account exposes. Then call `token_plan_submit_video` and poll with
  `token_plan_video_status`. If no specific model was requested, prefer `happywan`
  when it is listed, otherwise `wan3.0-video`. Use `happyhorse-1.1-t2v`,
  `happyhorse-1.1-i2v` or `happyhorse-1.1-r2v` when those are listed; use
  `wan3.0-video` for its all-in-one inputs. Keep the returned `task_id`. Poll with
  `wait_seconds` up to 120; if the task is still running, explain that it is still
  running and poll again when appropriate.
- Speech synthesis: call `token_plan_synthesize_speech`. Defaults are
  taken from the Bridge media settings when the call leaves them unspecified.
  Built-in defaults are `qwen-audio-3.0-tts-plus`, voice `longanhuan_v3.6`, mp3
  and 22050 Hz. The user can choose system or custom voice IDs in Bridge or
  pass `voice` explicitly.
- Speech recognition: call `token_plan_transcribe_audio` with an absolute local
  path or public URL. Use `format` when the format cannot be inferred.
- Decision model: call `token_plan_decision` with `state` and a `questions` map.
- To inspect the account's available non-reasoning models, call
  `token_plan_media_models`.

The tools save image, video and audio outputs under
`~/Documents/Codex-Bridge/token-plan-media` unless `output_dir` is supplied. Report
the returned absolute file paths to the user. Use `output_dir` when the user wants
files inside a specific project or folder.

Image generation, video generation, speech synthesis and speech recognition use
Token Plan quota and are billable. Only call these tools when the user asks for
the corresponding output or an automation explicitly calls for it. The model list
call is read-only and does not generate content.
