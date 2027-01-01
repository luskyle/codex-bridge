import base64
import email.message
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import token_plan_media as media
import token_plan_media_mcp as media_mcp


class FakeResponse:
    def __init__(self, data: bytes, content_type: str = "image/png"):
        self.data = data
        self.offset = 0
        headers = email.message.Message()
        headers["Content-Type"] = content_type
        self.headers = headers

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        if size is None or size < 0:
            size = len(self.data) - self.offset
        chunk = self.data[self.offset:self.offset + size]
        self.offset += len(chunk)
        return chunk


class FakeOpener:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        if self.error:
            raise self.error
        return self.response


class ImagePayloadTests(unittest.TestCase):
    def test_qwen_image_default_and_text_to_image_payload(self):
        payload = media.build_image_payload("一只戴帽子的猫")
        self.assertEqual(payload["model"], "qwen-image-3.0-pro")
        self.assertEqual(
            payload["input"],
            {"messages": [{"role": "user", "content": [{"text": "一只戴帽子的猫"}]}]},
        )
        self.assertNotIn("parameters", payload)

        payload = media.build_image_payload(
            "编辑这张图",
            model="qwen-image-3.0-pro",
            size="1024*1024",
            n=2,
            negative_prompt="模糊",
            prompt_extend=False,
            watermark=False,
            seed=7,
        )
        self.assertEqual(payload["parameters"], {
            "size": "1024*1024",
            "n": 2,
            "negative_prompt": "模糊",
            "prompt_extend": False,
            "watermark": False,
            "seed": 7,
        })

    def test_local_reference_image_is_encoded_as_data_url(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "reference.png"
            image.write_bytes(b"\x89PNG\r\n\x1a\nfake")
            payload = media.build_image_payload(
                "改成水彩画",
                model="wan2.7-image-pro",
                reference_images=[str(image)],
                thinking_mode=True,
                size="2K",
            )
        content = payload["input"]["messages"][0]["content"]
        self.assertEqual(content[0]["image"].split(",", 1)[0], "data:image/png;base64")
        self.assertEqual(content[1], {"text": "改成水彩画"})
        self.assertEqual(payload["parameters"], {"size": "2K", "thinking_mode": True})

    def test_unsupported_parameters_and_models_are_rejected(self):
        with self.assertRaisesRegex(media.TokenPlanMediaError, "图像生成模型"):
            media.build_image_payload("x", model="qwen4-max")
        with self.assertRaisesRegex(media.TokenPlanMediaError, "negative_prompt"):
            media.build_image_payload("x", model="wan2.7-image", negative_prompt="bad")
        with self.assertRaisesRegex(media.TokenPlanMediaError, "thinking_mode"):
            media.build_image_payload("x", thinking_mode=True)
        with self.assertRaisesRegex(media.TokenPlanMediaError, "n"):
            media.build_image_payload("x", n=0)
        with self.assertRaisesRegex(media.TokenPlanMediaError, "prompt"):
            media.build_image_payload(" ")


class VideoTests(unittest.TestCase):
    def test_happyhorse_submit_payload_and_task_response(self):
        with patch.object(
            media,
            "_api_request",
            return_value={"output": {"task_id": "task-123", "task_status": "PENDING"}, "request_id": "req-1"},
        ) as api:
            result = media.submit_video(
                prompt="海边日落",
                model="happyhorse-1.1-t2v",
                resolution="720P",
                ratio="16:9",
                duration=5,
            )
        payload = api.call_args.args[2]
        self.assertEqual(payload, {
            "model": "happyhorse-1.1-t2v",
            "input": {"prompt": "海边日落"},
            "parameters": {"resolution": "720P", "ratio": "16:9", "duration": 5},
        })
        self.assertEqual(api.call_args.kwargs["headers"], {"X-DashScope-Async": "enable"})
        self.assertEqual(api.call_args.kwargs["timeout"], 120)
        self.assertTrue(result["ok"])
        self.assertEqual(result["task_id"], "task-123")
        self.assertEqual(result["status"], "PENDING")
        self.assertFalse(result["completed"])

    def test_default_video_model_is_happywan(self):
        payload = media.build_video_payload(prompt="海边日落")
        self.assertEqual(payload["model"], "happywan")

    def test_happywan_reference_media_payload(self):
        payload = media.build_video_payload(
            prompt="参考图中的猫跳舞",
            model="happywan",
            media=[
                {"type": "reference_image", "url": "https://example.com/cat.png"},
                {"type": "reference_video", "url": "https://example.com/style.mp4"},
            ],
            reference_task_type="reference",
            resolution="720P",
            ratio="adaptive",
            duration=10,
            audio=True,
        )
        self.assertEqual(payload["model"], "happywan")
        self.assertEqual(payload["input"]["media"], [
            {"type": "reference_image", "url": "https://example.com/cat.png"},
            {"type": "reference_video", "url": "https://example.com/style.mp4"},
        ])
        self.assertEqual(payload["parameters"], {
            "resolution": "720P",
            "ratio": "adaptive",
            "duration": 10,
            "audio": True,
            "reference_task_type": "reference",
        })

    def test_video_task_polling_downloads_when_succeeded(self):
        responses = [
            {"output": {"task_id": "task-123", "task_status": "RUNNING"}, "request_id": "r1"},
            {
                "output": {"task_id": "task-123", "task_status": "SUCCEEDED", "video_url": "https://example.com/out.mp4"},
                "usage": {"duration": 5},
                "request_id": "r2",
            },
        ]
        with tempfile.TemporaryDirectory() as directory, patch.object(
            media, "_query_video_task", side_effect=responses
        ), patch.object(media, "_save_remote_asset", return_value={"path": str(Path(directory) / "out.mp4")}) as save:
            result = media.get_video_task("task-123", wait_seconds=10, output_dir=directory)
        self.assertTrue(result["ok"])
        self.assertTrue(result["completed"])
        self.assertEqual(result["status"], "SUCCEEDED")
        self.assertEqual(result["files"][0]["path"], str(Path(directory) / "out.mp4"))
        save.assert_called_once_with(
            "https://example.com/out.mp4", Path(directory).resolve(), "video-task-123", ".mp4"
        )

    def test_video_task_returns_pending_and_failure_states(self):
        with patch.object(
            media,
            "_query_video_task",
            return_value={"output": {"task_status": "RUNNING"}, "request_id": "req"},
        ):
            pending = media.get_video_task("task-123", wait_seconds=0)
        self.assertTrue(pending["ok"])
        self.assertFalse(pending["completed"])
        self.assertEqual(pending["status"], "RUNNING")

        with patch.object(
            media,
            "_query_video_task",
            return_value={"output": {"task_status": "FAILED", "message": "prompt rejected"}, "request_id": "req"},
        ):
            failed = media.get_video_task("task-123")
        self.assertFalse(failed["ok"])
        self.assertTrue(failed["completed"])
        self.assertIn("prompt rejected", failed["error"])


class SpeechTests(unittest.TestCase):
    def test_tts_payload_validation_and_synthesis(self):
        payload = media.build_speech_payload("你好", language_hints=["zh"])
        self.assertEqual(payload, {
            "model": "qwen-audio-3.0-tts-plus",
            "input": {
                "text": "你好",
                "voice": "longanhuan_v3.6",
                "format": "mp3",
                "sample_rate": 22050,
                "language_hints": ["zh"],
            },
        })
        with self.assertRaisesRegex(media.TokenPlanMediaError, "opus"):
            media.build_speech_payload("x", format="opus", sample_rate=22050)

        with tempfile.TemporaryDirectory() as directory, patch.object(
            media,
            "_api_request",
            return_value={
                "output": {"audio": {"url": "https://example.com/speech.mp3", "expires_at": 123}},
                "usage": {"characters": 2},
            },
        ), patch.object(
            media, "_save_remote_asset", return_value={"path": str(Path(directory) / "speech.mp3")}
        ) as save:
            result = media.synthesize_speech("你好", output_dir=directory)
        save.assert_called_once_with(
            "https://example.com/speech.mp3", Path(directory).resolve(), "speech", ".mp3"
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["voice"], "longanhuan_v3.6")
        self.assertEqual(result["files"][0]["path"], str(Path(directory) / "speech.mp3"))
        self.assertEqual(result["usage"], {"characters": 2})

    def test_asr_encodes_local_audio_and_parses_text(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "meeting.wav"
            audio.write_bytes(b"RIFF-fake-audio")
            with patch.object(
                media,
                "_api_request",
                return_value={
                    "output": {"text": "你好，世界", "sentence": {"text": "你好，世界", "words": []}},
                    "usage": {"duration": 2},
                    "request_id": "req-asr",
                },
            ) as api:
                result = media.transcribe_audio(
                    str(audio), sample_rate=16000, language_hints=["zh"]
                )
        payload = api.call_args.args[2]
        self.assertEqual(payload["model"], "qwen-audio-3.0-asr-flash")
        self.assertEqual(payload["parameters"], {
            "format": "wav", "sample_rate": "16000", "language_hints": ["zh"],
        })
        data = payload["input"]["messages"][0]["content"][0]["input_audio"]["data"]
        self.assertTrue(data.startswith("data:audio/wav;base64,"))
        self.assertEqual(base64.b64decode(data.split(",", 1)[1]), b"RIFF-fake-audio")
        self.assertEqual(api.call_args.kwargs["headers"], {"X-DashScope-SSE": "disable"})
        self.assertEqual(result["text"], "你好，世界")
        self.assertEqual(result["usage"], {"duration": 2})

    def test_asr_accepts_public_url_and_rejects_unknown_format(self):
        payload = media.build_asr_payload("https://example.com/a.mp3")
        self.assertEqual(payload["parameters"], {"format": "mp3"})
        self.assertEqual(
            payload["input"]["messages"][0]["content"][0]["input_audio"]["data"],
            "https://example.com/a.mp3",
        )
        with self.assertRaisesRegex(media.TokenPlanMediaError, "format"):
            media.build_asr_payload("https://example.com/audio-without-extension")


class FilesAndErrorsTests(unittest.TestCase):
    def test_remote_asset_is_downloaded_atomically_with_safe_name(self):
        opener = FakeOpener(FakeResponse(b"video-bytes", "video/mp4"))
        with tempfile.TemporaryDirectory() as directory, patch.object(media, "_opener", return_value=opener):
            result = media._save_remote_asset(
                "https://example.com/output?id=1", Path(directory), "video task/123", ".mp4"
            )
            path = Path(result["path"])
            self.assertEqual(path.read_bytes(), b"video-bytes")
            self.assertEqual(path.suffix, ".mp4")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertFalse(list(Path(directory).glob("*.part")))
        request, timeout = opener.requests[0]
        self.assertEqual(timeout, 300)
        self.assertEqual(request.full_url, "https://example.com/output?id=1")

    def test_data_url_asset_is_saved(self):
        with tempfile.TemporaryDirectory() as directory:
            result = media._save_remote_asset(
                "data:image/png;base64," + base64.b64encode(b"png").decode(),
                Path(directory),
                "image",
                ".png",
            )
            self.assertEqual(Path(result["path"]).suffix, ".png")
            self.assertEqual(Path(result["path"]).read_bytes(), b"png")
            self.assertEqual(result["mime_type"], "image/png")

    def test_api_error_body_is_preserved_without_leaking_key(self):
        body = b'{"code":"InvalidApiKey","message":"bad key","request_id":"req-bad"}'
        error = urllib.error.HTTPError(
            "https://example.com", 401, "Unauthorized",
            email.message.Message(), __import__("io").BytesIO(body),
        )
        opener = FakeOpener(error=error)
        with patch.object(media, "api_key", return_value="sk-sp-secret"), \
             patch.object(media, "_opener", return_value=opener):
            with self.assertRaises(media.TokenPlanAPIError) as raised:
                media._api_request("GET", "https://example.com")
        message = str(raised.exception)
        self.assertIn("HTTP 401", message)
        self.assertIn("InvalidApiKey", message)
        self.assertIn("req-bad", message)
        self.assertIn("bad key", message)
        self.assertNotIn("sk-sp-secret", message)

    def test_api_key_prefers_environment_then_configured_env_file(self):
        with patch.dict("os.environ", {"API_GPT_TOKEN_PLAN": "sk-sp-env"}, clear=False):
            self.assertEqual(media.api_key(), "sk-sp-env")
        with patch.dict("os.environ", {"API_GPT_TOKEN_PLAN": "", "TOKEN_PLAN_API_KEY": ""}, clear=False), \
             tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "token-plan.env"
            env.write_text("API_GPT_TOKEN_PLAN=sk-sp-file\n")
            with patch.object(media, "TOKEN_PLAN_ENV", env):
                self.assertEqual(media.api_key(), "sk-sp-file")

    def test_model_classification(self):
        expected = {
            "qwen-image-3.0-pro": "image_generation",
            "wan2.7-image": "image_generation",
            "happyhorse-1.1-t2v": "video_generation",
            "happywan": "video_generation",
            "wan3.0-video": "video_generation",
            "qwen-audio-3.0-tts-plus": "speech_synthesis",
            "qwen-audio-3.0-asr-flash": "speech_recognition",
            "qwen-audio-3.0-realtime-plus": "realtime_audio",
            "decision-model": "decision",
            "qwen4-max": "text",
        }
        for model_id, group in expected.items():
            with self.subTest(model=model_id):
                self.assertEqual(media.classify_model(model_id), group)


class McpTests(unittest.TestCase):
    def test_tool_manifest_exposes_media_capabilities(self):
        response = media_mcp.respond("tools/list", {})
        names = {tool["name"] for tool in response["tools"]}
        self.assertEqual(names, {
            "token_plan_media_models",
            "token_plan_generate_image",
            "token_plan_submit_video",
            "token_plan_video_status",
            "token_plan_synthesize_speech",
            "token_plan_transcribe_audio",
            "token_plan_decision",
        })
        initialize = media_mcp.respond("initialize", {})
        self.assertEqual(initialize["serverInfo"]["name"], "token-plan-media")
        self.assertIn("tools", initialize["capabilities"])

    def test_tool_call_returns_structured_content(self):
        with patch.object(
            media, "generate_image", return_value={"ok": True, "files": [{"path": "/tmp/a.png"}]}
        ):
            result = media_mcp.call_tool("token_plan_generate_image", {"prompt": "猫"})
        self.assertEqual(result["structuredContent"]["files"][0]["path"], "/tmp/a.png")
        self.assertIn('"/tmp/a.png"', result["content"][0]["text"])
        self.assertNotIn("isError", result)

    def test_tool_errors_are_marked(self):
        with patch.object(
            media,
            "synthesize_speech",
            side_effect=media.TokenPlanMediaError("未配置 Key"),
        ):
            result = media_mcp.call_tool("token_plan_synthesize_speech", {"text": "x"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["error"], "未配置 Key")
        with patch.object(
            media,
            "generate_image",
            side_effect=media.TokenPlanAPIError("quota exceeded", status=429, code="QuotaExceeded"),
        ):
            result = media_mcp.call_tool("token_plan_generate_image", {"prompt": "x"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["status"], 429)
        self.assertEqual(result["structuredContent"]["code"], "QuotaExceeded")

    def test_failed_video_task_is_reported_as_tool_error(self):
        with patch.object(
            media,
            "get_video_task",
            return_value={"ok": False, "completed": True, "task_id": "task-123", "status": "FAILED", "error": "failed"},
        ):
            result = media_mcp.call_tool("token_plan_video_status", {"task_id": "task-123"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["status"], "FAILED")


if __name__ == "__main__":
    unittest.main()
