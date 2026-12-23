import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import speed_monitor


class FakeClock:
    def __init__(self, value=100.0):
        self.value = value

    def __call__(self):
        return self.value


class LiveSpeedTrackerTests(unittest.TestCase):
    def make_tracker(self, clock):
        return speed_monitor.LiveSpeedTracker(clock=clock, wall=lambda: 1798000000 + clock() - 100)

    def test_streaming_deltas_produce_speed_and_series(self):
        clock = FakeClock(100.0)
        tracker = self.make_tracker(clock)
        tracker.start("req-1", "token-plan-auto")
        clock.value = 100.5
        tracker.observe(
            "req-1",
            {"type": "response.output_text.delta", "delta": "hello world " * 10},
        )
        clock.value = 101.0
        tracker.observe(
            "req-1",
            {"type": "response.output_text.delta", "delta": "more text " * 20},
        )
        with tempfile.TemporaryDirectory() as directory:
            speed_file = Path(directory) / "live-speed.json"
            with patch.object(speed_monitor, "SPEED_DIR", Path(directory)), \
                 patch.object(speed_monitor, "SPEED_FILE", speed_file):
                payload = tracker.sample()
                saved = json.loads(speed_file.read_text())
        self.assertTrue(payload["active"])
        self.assertGreater(payload["tokens_per_second"], 0)
        self.assertEqual(payload["model"], "token-plan-auto")
        self.assertEqual(payload["estimated_tokens"], saved["estimated_tokens"])
        self.assertEqual(len(saved["series"]), 1)
        for chunk_type in (
            "response.function_call_arguments.delta",
            "response.reasoning_text.delta",
            "response.future_unknown_text.delta",
        ):
            clock.value += 0.5
            tracker.observe("req-1", {"type": chunk_type, "delta": "abc"})
        self.assertGreater(tracker.sample()["tokens_per_second"], 0)

    def test_all_delta_shapes_are_counted_without_double_counting(self):
        clock = FakeClock(100.0)
        tracker = self.make_tracker(clock)
        tracker.start("req-done", "token-plan-auto")
        clock.value = 100.5
        tracker.observe(
            "req-done",
            {"type": "response.output_text.delta", "item_id": "msg_1", "delta": "hello " * 10},
        )
        clock.value = 101.0
        tracker.observe(
            "req-done",
            {"type": "response.output_text.done", "item_id": "msg_1", "text": "hello " * 20},
        )
        after_done = tracker.requests["req-done"]["estimated_tokens"]
        expected = speed_monitor.estimate_tokens("hello " * 20)
        self.assertEqual(after_done, expected)
        tracker.observe(
            "req-done",
            {"type": "response.output_text.done", "item_id": "msg_1", "text": "hello " * 20},
        )
        self.assertEqual(tracker.requests["req-done"]["estimated_tokens"], expected)
        clock.value = 101.3
        tracker.observe(
            "req-done",
            {"type": "response.output_text.done", "text": "done only " * 10},
        )
        self.assertGreater(tracker.requests["req-done"]["estimated_tokens"], expected)
        tracker.observe("req-done", {"type": "response.output_item.done", "item": {}})
        tracker.observe("req-done", {"type": "response.audio.delta", "delta": "QUJD" * 100})
        tracker.sample()
        self.assertEqual(
            tracker.requests["req-done"]["estimated_tokens"],
            expected + speed_monitor.estimate_tokens("done only " * 10),
        )

    def test_enum_event_types_are_normalized(self):
        class ResponsesAPIStreamEvents:
            OUTPUT_TEXT_DELTA = None

        # Reproduce the LiteLLM enum the streaming hook exposes.
        import enum

        class EventType(enum.Enum):
            OUTPUT_TEXT_DELTA = "response.output_text.delta"
            REASONING_TEXT_DELTA = "response.reasoning_text.delta"

        clock = FakeClock(100.0)
        tracker = self.make_tracker(clock)
        tracker.start("req-enum", "token-plan-glm-5.4")
        clock.value = 100.5
        tracker.observe(
            "req-enum",
            {"type": EventType.REASONING_TEXT_DELTA, "delta": "thinking step " * 10},
        )
        clock.value = 101.0
        tracker.observe(
            "req-enum",
            {"type": EventType.OUTPUT_TEXT_DELTA, "delta": "1, 2, 3, 4, 5, 6, 7, 8, 9, 10"},
        )
        payload = tracker.sample()
        self.assertGreater(payload["estimated_tokens"], 10)
        self.assertGreater(payload["tokens_per_second"], 0)

    def test_chat_completion_deltas_are_observed(self):
        clock = FakeClock(100.0)
        tracker = self.make_tracker(clock)
        tracker.start("req-2", "gpt-test")
        clock.value = 100.5
        tracker.observe(
            "req-2",
            {"choices": [{"index": 0, "delta": {"content": "hello " * 20}}]},
        )
        clock.value = 101.0
        tracker.observe(
            "req-2",
            {"choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": "{\"q\": 1}"}}
            ]}}]},
        )
        tracker.observe(
            "req-2",
            {"choices": [{"index": 0, "delta": {"reasoning": "step", "function_call": {"arguments": "{\"x\": 2}"}}}]},
        )
        tracker.observe("req-2", {"choices": [{"index": 1, "text": "completion chunk"}]})
        payload = tracker.sample()
        self.assertGreater(payload["estimated_tokens"], 0)
        self.assertGreater(payload["tokens_per_second"], 0)

    def test_finished_request_drops_speed_to_zero(self):
        clock = FakeClock(100.0)
        tracker = self.make_tracker(clock)
        tracker.start("req-3", "token-plan-auto")
        clock.value = 100.5
        tracker.observe("req-3", {"type": "response.output_text.delta", "delta": "abcdef " * 20})
        tracker.finish("req-3")
        clock.value = 102.0
        payload = tracker.sample()
        self.assertFalse(payload["active"])
        self.assertEqual(payload["tokens_per_second"], 0.0)
        self.assertEqual(payload["series"][-1][1], 0.0)

    def test_sample_is_skipped_without_requests(self):
        clock = FakeClock(100.0)
        tracker = self.make_tracker(clock)
        self.assertIsNone(tracker.sample())

    def test_ten_second_bucket_average_is_written_to_heatmap(self):
        clock = FakeClock(100.0)
        tracker = self.make_tracker(clock)
        tracker.start("req-heat", "token-plan-auto")
        snapshots = [
            {
                "speed": speed,
                "active": True,
                "model": "token-plan-auto",
                "estimated_tokens": 10,
                "elapsed": 1.0,
                "ttft": 0.2,
            }
            for speed in (40.0, 60.0, 80.0, 100.0, 0.0, 0.0)
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(speed_monitor, "SPEED_DIR", root), \
                 patch.object(speed_monitor, "SPEED_FILE", root / "live-speed.json"), \
                 patch.object(
                     speed_monitor, "SPEED_HEATMAP_FILE", root / "speed-heatmap.json"
                 ), \
                 patch.object(tracker, "_current", side_effect=snapshots):
                for offset, wall in enumerate(
                    (1000.0, 1002.0, 1004.0, 1006.0, 1008.0, 1010.0)
                ):
                    clock.value = 100.0 + offset
                    tracker.sample(wall_now=wall)
                saved = json.loads((root / "speed-heatmap.json").read_text())
        self.assertEqual(saved["bucket_seconds"], 10)
        self.assertEqual(saved["values"], [[1000.0, 56.0]])

    def test_load_heatmap_keeps_only_last_24_hours(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "speed-heatmap.json"
            now = 100000.0
            path.write_text(json.dumps({
                "values": [
                    [now - 86400 - 10, 80.0],
                    [now - 3600, 60.5],
                    [now - 10, 0.0],
                    ["bad", 10.0],
                ]
            }))
            with patch.object(speed_monitor, "SPEED_HEATMAP_FILE", path):
                tracker = speed_monitor.LiveSpeedTracker(
                    wall=lambda: now, load_heatmap=True
                )
        self.assertEqual(list(tracker.heatmap), [(now - 3600, 60.5)])


if __name__ == "__main__":
    unittest.main()
