import asyncio
import unittest

import tool_call_repair


def user(text="hello"):
    return {"role": "user", "content": text}


def custom_call(call_id="call_1", name="exec"):
    return {
        "type": "custom_tool_call",
        "id": "ctc_item_" + call_id,
        "status": "completed",
        "call_id": call_id,
        "name": name,
        "input": "echo hi",
    }


def custom_output(call_id="call_1", text="hi"):
    return {
        "type": "custom_tool_call_output",
        "id": "ctco_" + call_id,
        "call_id": call_id,
        "output": [{"type": "input_text", "text": text}],
    }


def function_call(call_id="call_fn_1"):
    return {
        "type": "function_call",
        "call_id": call_id,
        "name": "shell",
        "arguments": '{"cmd":"echo hi"}',
    }


def function_output(call_id="call_fn_1", text="hi"):
    return {"type": "function_call_output", "call_id": call_id, "output": text}


class RepairTests(unittest.TestCase):
    def test_moves_custom_tool_output_before_interleaved_user_message(self):
        first = user("first")
        call = custom_call()
        goal = user("goal changed")
        output = custom_output()
        last = user("continue")
        data = {"input": [first, call, goal, output, last]}

        self.assertTrue(tool_call_repair.repair_responses_request(data))
        self.assertEqual(data["input"], [first, call, output, goal, last])
        self.assertIs(data["input"][0], first)
        self.assertIs(data["input"][1], call)
        self.assertIs(data["input"][2], output)

    def test_moves_function_call_output_before_reasoning_item(self):
        call = function_call()
        reasoning = {"type": "reasoning", "id": "rs_1", "summary": []}
        output = function_output()
        last = user()
        data = {"input": [call, reasoning, output, last]}

        self.assertTrue(tool_call_repair.repair_responses_request(data))
        self.assertEqual(data["input"], [call, output, reasoning, last])

    def test_parallel_calls_are_grouped_with_all_outputs_before_messages(self):
        call_a = custom_call("call_a")
        call_b = custom_call("call_b")
        output_a = custom_output("call_a", "a")
        output_b = custom_output("call_b", "b")
        first = user()
        goal = user("goal changed")
        last = user("continue")
        data = {"input": [first, call_a, call_b, goal, output_a, output_b, last]}

        self.assertTrue(tool_call_repair.repair_responses_request(data))
        self.assertEqual(data["input"], [first, call_a, call_b, output_a, output_b, goal, last])

    def test_valid_history_is_returned_without_replacing_input(self):
        items = [user(), custom_call(), custom_output(), user("next")]
        data = {"input": items}

        self.assertFalse(tool_call_repair.repair_responses_request(data))
        self.assertIs(data["input"], items)

    def test_missing_output_is_synthesized(self):
        call = custom_call()
        goal = user("goal changed")
        data = {"input": [user(), call, goal, user("continue")]}

        self.assertTrue(tool_call_repair.repair_responses_request(data))
        repaired = data["input"]
        self.assertEqual(len(repaired), 5)
        self.assertIs(repaired[1], call)
        self.assertEqual(repaired[2]["type"], "custom_tool_call_output")
        self.assertEqual(repaired[2]["call_id"], call["call_id"])
        self.assertEqual(repaired[2]["output"], tool_call_repair.MISSING_TOOL_OUTPUT)
        self.assertIs(repaired[3], goal)

    def test_missing_function_output_is_synthesized(self):
        call = function_call()
        data = {"input": [user(), call, user("continue")]}

        self.assertTrue(tool_call_repair.repair_responses_request(data))
        self.assertEqual(data["input"][2]["type"], "function_call_output")
        self.assertEqual(data["input"][2]["call_id"], call["call_id"])

    def test_orphan_output_is_dropped_and_earlier_output_moves_after_call(self):
        orphan = custom_output("call_missing")
        data = {"input": [user(), orphan, user("continue")]}
        self.assertTrue(tool_call_repair.repair_responses_request(data))
        self.assertEqual(data["input"], [user(), user("continue")])

        call = custom_call()
        output = custom_output()
        data = {"input": [user(), output, call, user("continue")]}
        self.assertTrue(tool_call_repair.repair_responses_request(data))
        self.assertEqual(data["input"], [user(), call, output, user("continue")])

    def test_unsupported_call_without_output_is_dropped(self):
        call = {"type": "computer_call", "call_id": "call_computer", "action": {}}
        data = {"input": [user(), call, user("continue")]}
        self.assertTrue(tool_call_repair.repair_responses_request(data))
        self.assertEqual(data["input"], [user(), user("continue")])

    def test_previous_response_id_and_non_list_input_are_untouched(self):
        items = [user(), custom_output("call_missing")]
        stateful = {"previous_response_id": "resp_1", "input": items}
        self.assertFalse(tool_call_repair.repair_responses_request(stateful))
        self.assertIs(stateful["input"], items)

        text = {"input": "hello"}
        self.assertFalse(tool_call_repair.repair_responses_request(text))
        self.assertEqual(text["input"], "hello")

    def test_callback_only_repairs_responses_calls(self):
        data = {"input": [user(), custom_call(), user("goal"), custom_output()]}
        asyncio.run(
            tool_call_repair.proxy_handler_instance.async_pre_call_hook(
                None, None, data, "acompletion"
            )
        )
        self.assertEqual([item["type"] if "type" in item else "user" for item in data["input"]],
                         ["user", "custom_tool_call", "user", "custom_tool_call_output"])

        asyncio.run(
            tool_call_repair.proxy_handler_instance.async_pre_call_hook(
                None, None, data, "aresponses"
            )
        )
        self.assertEqual([item["type"] if "type" in item else "user" for item in data["input"]],
                         ["user", "custom_tool_call", "custom_tool_call_output", "user"])


if __name__ == "__main__":
    unittest.main()
