"""Protocol fixtures. No live credentials, web access or paid retries."""

from copy import deepcopy
import io
import json
import unittest
from unittest.mock import Mock, patch

from model_api import ModelError
from providers.deepseek import CompletionError, DeepSeek, create_connection


TOOLS = [{"type": "function", "function": {"name": "read_source", "parameters": {"type": "object"}}}]
PROMPT = [{"role": "user", "content": "Read this public source."}]


def tool_call(identifier):
    return {"id": identifier, "type": "function",
            "function": {"name": "read_source", "arguments": "{}"}}


def reply(reason="stop", content="ok", **extra):
    return {"choices": [{"finish_reason": reason, "message": {
        "role": "assistant", "content": content, **extra}}],
        "usage": {"total_tokens": 78, "prompt_tokens": 65, "completion_tokens": 13}}


class ProviderTest(unittest.TestCase):
    def setUp(self):
        self.transport = Mock(return_value=reply())
        self.connection = create_connection("example-test-key")
        self.client = DeepSeek(self.connection, transport=self.transport)

    def complete(self, history=PROMPT, tools=TOOLS, json_mode=False):
        return self.client.complete(history, tools=tools, max_tokens=20_000, timeout=90, json_mode=json_mode)

    def test_low_auto_official_url_limits_and_separate_json_review(self):
        self.complete()
        request = self.transport.call_args
        self.assertEqual(request.args[0], "https://api.deepseek.com/chat/completions")
        self.assertEqual(request.kwargs["timeout"], 85)
        body = request.args[1]
        self.assertEqual((body["model"], body["reasoning_effort"], body["max_tokens"]),
                         ("deepseek-flash", "low", 16_000))
        self.assertEqual((body["tools"], body["tool_choice"]), (TOOLS, "auto"))
        self.assertNotIn("response_format", body)
        self.assertNotIn("example-test-key", str(body))
        self.complete(tools=[], json_mode=True)
        review = self.transport.call_args.args[1]
        self.assertEqual(review["response_format"], {"type": "json_object"})
        self.assertNotIn("tools", review)
        self.assertNotIn("tool_choice", review)

    def test_native_multiple_calls_and_private_continuation_are_preserved(self):
        raw = reply("tool_calls", None, tool_calls=[tool_call("a"), tool_call("b")],
                    reasoning_content="private-fixture")
        self.transport.side_effect = [raw, reply()]
        response = self.complete()
        self.assertEqual(response, raw)
        history = PROMPT + [response["choices"][0]["message"],
                            {"role": "tool", "tool_call_id": "a", "content": "denied"},
                            {"role": "tool", "tool_call_id": "b", "content": "source"}]
        original = deepcopy(history)
        self.complete(history)
        self.assertEqual(self.transport.call_args.args[1]["messages"], original)

    def test_invalid_history_and_server_side_tools_never_transmit(self):
        msg = reply("tool_calls", "", tool_calls=[tool_call("a")])["choices"][0]["message"]
        for history in (PROMPT + [msg], PROMPT + [msg, {"role": "tool", "tool_call_id": "b"}],
                        [{"role": "user", "content": [{"type": "file", "file_id": "private"}]}],
                        [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://example.org/"}}]}]):
            with self.assertRaises(CompletionError):
                self.complete(history)
        with self.assertRaises(CompletionError):
            self.complete(tools=[{"type": "deepseek_web_search"}])
        self.transport.assert_not_called()

    def test_invalid_or_incomplete_responses_never_become_answers(self):
        for raw in (reply("stop", "  "), reply("length", "private-fixture"),
                    reply("aborted"), reply("content_filter"), reply("insufficient_system_resource"),
                    reply("unknown"), reply("tool_calls", "", tool_calls=[]),
                    reply("stop", "ok", tool_calls=[tool_call("a")]),
                    reply("tool_calls", None, tool_calls=[tool_call("a"), tool_call("a")])):
            self.transport.return_value = raw
            with self.subTest(reason=raw["choices"][0]["finish_reason"]), self.assertRaises(CompletionError) as error:
                self.complete()
            self.assertNotIn("private-fixture", str(error.exception))
            self.assertEqual(error.exception.usage["total_tokens"], 78)

    def test_no_tools_allowed_for_reviewer(self):
        self.transport.return_value = reply("tool_calls", None, tool_calls=[tool_call("a")])
        with self.assertRaises(CompletionError):
            self.complete(tools=[])

    def test_failure_and_timeout_are_safe_without_retry(self):
        self.transport.side_effect = [TimeoutError("private-fixture"), ModelError("private-fixture")]
        for expected in ("timeout", "transport"):
            with self.assertRaises(CompletionError) as error:
                self.complete()
            self.assertEqual(error.exception.code, expected)
            self.assertNotIn("private-fixture", str(error.exception))
        self.assertEqual(self.transport.call_count, 2)

    def test_late_response_is_discarded_but_usage_accounted(self):
        with patch("providers.deepseek.monotonic", side_effect=[0, 86]), self.assertRaises(CompletionError) as error:
            self.complete()
        self.assertEqual(error.exception.usage["total_tokens"], 78)

    def test_both_controlled_cases_through_http_adapter_without_network(self):
        from agent.demo import DemoClient, run_case

        def respond(request, timeout):
            self.assertEqual(request.full_url, "https://api.deepseek.com/chat/completions")
            self.assertEqual(request.get_header("Authorization"), "Bearer example-test-key")
            self.assertLessEqual(timeout, 85)
            body = json.loads(request.data)
            history = body["messages"]
            review = bool(body.get("response_format"))
            if review:
                self.assertNotIn("private-reasoning", str(history))
                self.assertNotIn("tools", body)
            else:
                for message in history:
                    if message["role"] == "assistant":
                        self.assertEqual(message["reasoning_content"], "private-reasoning")
            raw = DemoClient().complete(history, tools=body.get("tools", []), max_tokens=body["max_tokens"],
                                        timeout=timeout, json_mode=review)
            raw["choices"][0]["message"]["reasoning_content"] = "private-reasoning"
            return io.BytesIO(json.dumps(raw).encode())

        for variant in ("A", "B"):
            with self.subTest(variant=variant), patch("model_api.build_opener") as opener:
                opener.return_value.open.side_effect = respond
                result = run_case(DeepSeek(self.connection), variant)
                self.assertTrue(result["checks"] and all(result["checks"].values()))
                self.assertEqual(result["usage"]["calls"], opener.return_value.open.call_count)
                self.assertEqual(result["usage"]["stages"][-1]["stage"], "review")
                self.assertNotIn("private-reasoning", str(result))
                self.assertNotIn("example-test-key", str(result))


if __name__ == "__main__":
    unittest.main()
