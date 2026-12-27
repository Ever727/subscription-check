"""V3 profile integration and protocol tests. No provider or network access."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from conversations import HistoryError
from model_profiles import Connection, ProfileStore, read_profile
from providers.custom import CustomClient
from providers.deepseek import CompletionError
from storage.v3 import V3Service
from tests.test_provider import TOOLS, PROMPT
from tests.test_v3_service import fixture, ident, response, send


CHAT = {"model": "fixture-model", "label": "fixture", "base_url": "https://model.example/v1",
        "auth": "key", "api_key": "fixture-secret", "protocol": "chat", "temperature": 0.2,
        "max_tokens": 3500, "token_parameter": "max_completion_tokens"}


class ProfileTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "model-profiles.json"
        env = patch.dict(os.environ, {"OPENAI_API_KEY": "", "SUBSCRIPTION_MODEL_FIXTURE": "secret-env"})
        env.start()
        self.addCleanup(env.stop)
        self.service = V3Service(self.root, allow_web=False)

    def action(self, name, data):
        return self.service.model_action("/api/models/" + name, data)

    def test_saved_profiles_reused_without_changing_legacy_file(self):
        profiles = ProfileStore(self.path)
        profiles.save(CHAT)  # In-memory credential will be lost upon restart.
        selected = profiles.save({**CHAT, "auth": "env", "key_env": "SUBSCRIPTION_MODEL_FIXTURE"})
        original = self.path.read_bytes()
        service = V3Service(self.root, prefer_saved=True)
        config = service.config()
        self.assertEqual(config["custom_id"], selected["selected_id"])
        self.assertEqual(config["provider"], "custom")
        self.assertEqual(config["recipient"], CHAT["base_url"] + "/chat/completions")
        self.assertTrue(config["has_key"])
        self.assertFalse(config["images"])
        self.assertEqual(config["budget"]["output_tokens"], 3500)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertNotIn("fixture-secret", str(config) + str(original))
        self.assertNotIn("secret-env", str(config) + str(original))
        self.assertEqual(V3Service(self.root, provider="paratera").config()["provider"], "paratera")
        self.assertEqual(self.service.config()["custom_id"], "")

    def test_fast_review_only_for_known_low_effort_profile_and_never_bypasses_review(self):
        profile = {**CHAT, "model":"DeepSeek-V4.1-Flash-1017-EV",
                   "base_url":"https://llmapi.paratera.com/v1", "reasoning":"low"}
        s = self.service
        config = self.action("save", profile)
        self.assertTrue(config["fast_review"])
        draft = s.preview({**fixture(s.new()), "demo":False})
        self.assertTrue(draft["fast_review"])
        self.assertEqual(draft["review_recipient"], draft["recipient"])
        with patch("model_api.ModelClient.request", side_effect=[
                response("前三个月每月16元。〔E1〕"), response({"decision":"approve"})]) as client:
            saved = send(s, draft)
        self.assertEqual(saved["turns"][0]["result"]["review"]["decision"], "approve")
        writer, reviewer = [row.args[1] for row in client.call_args_list]
        self.assertNotIn("thinking", writer)
        self.assertEqual(writer["reasoning_effort"], "low")
        self.assertEqual(reviewer["thinking"], {"type":"disabled"})
        self.assertEqual(reviewer["response_format"], {"type":"json_object"})
        self.assertNotIn("reasoning_effort", reviewer)
        for change in ({"review_reasoning":"follow"}, {"base_url":"https://model.example/v1"},
                       {"model":"fixture-other"}, {"reasoning":"high"}):
            cfg = self.action("save", {**profile, **change})
            self.assertFalse(cfg["fast_review"])
            data = s.custom_client().payload(PROMPT, [], 1000, True)
            self.assertNotIn("thinking", data)
            self.assertEqual(data["reasoning_effort"], change.get("reasoning","low"))

    def test_guest_and_demo_do_not_load_or_modify_local_settings(self):
        self.path.write_text("not profiles")
        for options in ({"demo_only": True}, {"allow_models": False}, {"client_factory": Mock()}):
            service = V3Service(self.root, prefer_saved=True, **options)
            self.assertNotIn("models", service.config())
            for name in ("test", "discover", "save", "select", "remove"):
                with self.assertRaises(HistoryError) as error:
                    service.model_action("/api/models/" + name, CHAT)
                self.assertEqual(error.exception.status, 403)

    def test_damaged_file_does_not_block_builtin_or_get_overwritten(self):
        self.path.write_text("malformed fixture")
        service = V3Service(self.root, prefer_saved=True)
        config = service.config()
        self.assertEqual(config["provider"], "deepseek")
        self.assertIn("model_error", config)
        self.assertNotIn("malformed fixture", str(config))
        with self.assertRaises(HistoryError):
            service.model_action("/api/models/save", CHAT)
        self.assertEqual(self.path.read_text(), "malformed fixture")

    def test_switch_while_request_is_in_flight_discards_late_result(self):
        self.action("save", CHAT)
        s = self.service
        session = s.new()
        preview = s.preview({**fixture(session), "demo": False})

        def change_before_reply(*args, **kwargs):
            self.action("select", {"id": ""})
            return response("本期权益继续有效。〔E1〕")

        with patch("model_api.ModelClient.request", side_effect=change_before_reply) as request:
            send(s, preview, status="cancelled")
            self.assertEqual(request.call_count, 1)
        self.assertFalse(s.list()["conversations"])

    def test_discovery_probe_and_ephemeral_key(self):
        with patch("model_api.ModelClient.request", side_effect=[
                {"data": [{"id": "m"}]}, response({"ready": True})]) as request:
            self.assertEqual(self.action("discover", {**CHAT, "model": ""}), {"models": ["m"]})
            self.assertEqual(request.call_args.args[0], CHAT["base_url"] + "/models")
            self.assertTrue(self.action("test", CHAT)["passed"])
            self.assertNotIn("fixture-secret", str(request.call_args_list))
            self.assertFalse(self.path.exists())
        identifier = self.action("save", CHAT)["custom_id"]
        with self.assertRaises(HistoryError):
            self.service.set_key("builtin-only")
        self.assertEqual(self.service.custom_client().key, "fixture-secret")
        # Reusing an id at a new host cannot move a process-only credential.
        updated = self.action("save", {**CHAT, "id": identifier, "api_key": "",
                                        "base_url": "https://other.example/v1"})
        self.assertFalse(updated["has_key"])
        self.assertNotIn("fixture-secret", self.path.read_text())
        deleted = self.action("remove", {"id": identifier})
        self.assertEqual(deleted["models"], [])
        self.assertEqual(deleted["provider"], "deepseek")

    def test_cancel_stale_grant_and_isolate_history_by_profile_and_model(self):
        s = self.service
        one = self.action("save", CHAT)["custom_id"]
        data = {**fixture(s.new()), "demo": False}
        preview = s.preview(data)
        two = self.action("save", CHAT)["custom_id"]
        self.assertNotEqual(one, two)
        with self.assertRaises(HistoryError):
            send(s, preview)
        with patch("model_api.ModelClient.request", side_effect=[
                response("本期权益继续有效。〔E1〕"), response({"decision": "approve", "outcome": "answered"})]) as request:
            preview = s.preview(data)
            self.assertFalse(request.called)
            session = send(s, preview)
            turn = session["turns"][-1]
            self.assertEqual(turn["profile_id"], two)
            self.assertEqual(turn["result"]["review"]["decision"], "approve")
            self.assertNotIn("fixture-secret", str(session) + str(preview))
            answer, review = request.call_args_list
            for call in (answer, review):
                self.assertEqual(call.args[0], preview["recipient"])
                self.assertEqual(call.args[1]["model"], CHAT["model"])
                self.assertLessEqual(call.args[1]["max_completion_tokens"], 3500)
                self.assertEqual(call.args[1]["temperature"], 0.2)
            self.assertTrue(answer.args[1]["tools"])
            self.assertNotIn("tools", review.args[1])
            self.assertEqual(review.args[1]["response_format"], {"type": "json_object"})

        follow = {**ident(session), "demo": False, "message": "继续"}
        def check_isolation():
            with self.assertRaises(ValueError):
                s.preview({**follow, "history_selection": [1]})
            new = s.preview(follow)
            self.assertEqual(new["mode"], "switch")
            self.assertEqual(new["history"], [])

        self.action("select", {"id": one})
        check_isolation()
        self.action("select", {"id": two})
        self.assertEqual(s.preview({**follow, "history_selection": [1]})["history_selection"], [1])
        self.action("save", {**CHAT, "id": two, "model": "other-model", "api_key": ""})
        check_isolation()
        self.assertFalse(self.action("select", {"id": ""})["custom_id"])


def completed(*items):
    return {"status": "completed", "output": list(items),
            "usage": {"total_tokens": 80, "input_tokens": 52, "output_tokens": 28}}


class ResponsesTests(unittest.TestCase):
    def setUp(self):
        profile = read_profile({**CHAT, "protocol": "responses", "reasoning": "low", "web": True},
                               "fixture-id")
        self.transport = Mock()
        self.client = CustomClient(Connection(profile, "fixture-key"), transport=self.transport)

    def ask(self, messages=PROMPT, review=False):
        return self.client.complete(messages, tools=[] if review else TOOLS,
                                    timeout=5, max_tokens=4000, json_mode=review)

    def test_local_function_roundtrip_and_independent_review(self):
        text = completed({"type": "message", "content": [{"type": "output_text", "text": "ok"}]})
        self.transport.side_effect = [
            completed({"type": "reasoning", "encrypted_content": "opaque-fixture"},
                      {"type": "function_call", "name": "read_source", "call_id": "a", "arguments": "{}"}),
            text, text]
        first = self.ask()
        self.assertEqual(first["usage"]["prompt_tokens"], 52)
        history = PROMPT + [first["choices"][0]["message"],
                            {"role": "tool", "tool_call_id": "a", "content": "example"}]
        self.ask(history)
        self.ask(review=True)
        original, second, review = [call.args[1] for call in self.transport.call_args_list]
        self.assertFalse(original["store"])
        self.assertEqual(original["max_output_tokens"], 3500)
        self.assertEqual([tool["type"] for tool in original["tools"]], ["function"])
        self.assertNotIn("opaque-fixture", str(first))
        self.assertIn("opaque-fixture", str(second))
        self.assertEqual(second["input"][-1], {"type": "function_call_output", "call_id": "a", "output": "example"})
        self.assertNotIn("tools", review)
        self.assertNotIn("opaque-fixture", str(review))
        self.assertEqual(review["text"]["format"]["type"], "json_object")

    def test_incomplete_or_server_side_tools_do_not_become_answers(self):
        self.transport.side_effect = [{"status": "incomplete"}, completed({"type": "web_search_call"})]
        for _ in range(2):
            with self.assertRaises(CompletionError):
                self.ask()
        self.assertEqual(self.transport.call_count, 2)
