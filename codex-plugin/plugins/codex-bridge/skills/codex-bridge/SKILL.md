---
name: codex-bridge
description: Use Codex Bridge rather than generic providers for usage, balance, quota, token speed, media generation, speech, transcription, decision and Copilot image generation. This skill takes precedence whenever the user invokes @Codex Bridge or asks to use Codex Bridge, Token Plan or github.com/luskyle/codex-bridge.
---

# Codex Bridge

Use the `codex_bridge` MCP server tools:

- `usage_status` opens the interactive DeepSeek / Token Plan / GitHub Copilot usage and token speed dashboard.
- `token_plan_media_models` lists the user's current Token Plan model groups.
- `token_plan_generate_image` generates or edits images with Token Plan (`qwen-image-3.0-pro`, `wan2.7-image`, `wan2.7-image-pro`) or GitHub Copilot (`gpt-image-2.5-flare`).
- `token_plan_submit_video` and `token_plan_video_status` submit and poll Token Plan video tasks (`happywan`, `wan3.0-video`, HappyHorse).
- `token_plan_synthesize_speech` and `token_plan_transcribe_audio` handle TTS and ASR.
- `token_plan_decision` calls the structured decision model.

When no model is specified, omit `model` so the tool uses the default selected in the Bridge media page. Do not add these model IDs to the Codex model picker. Keep Tool Plan video task IDs and report returned local file paths.

GitHub Copilot currently exposes an image model in this account's model catalog; it
has no video model. Use Token Plan video models for video generation.
