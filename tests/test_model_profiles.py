import base64
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import URLError

from model_api import ModelError, connect, test_connection as probe_connection
from model_profiles import ENV_ID, OPENAI_BASE, ProfileStore


def profile(**changes):
    return {"label": "工作模型", "base_url": "https://example.org/v1", "model": "example-text", "auth": "none", **changes}


def opener_with(*responses):
    opener = Mock()
    opener.open.side_effect = [io.BytesIO(json.dumps(item).encode()) for item in responses]
    return opener


class ProfileTest(unittest.TestCase):
    def setUp(self):
        env = patch("model_profiles.os.environ", {})
        env.start()
        self.addCleanup(env.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "profiles.json"
        self.store = ProfileStore(self.path)

    def test_profile_survives_restart_and_the_key_is_private(self):
        key = "temporary-test-credential"
        saved = self.store.save(profile(auth="key", api_key=key))
        identifier = saved["selected_id"]
        self.assertTrue(saved["models"][0]["ready"])
        self.assertNotIn(key, json.dumps(saved))
        self.assertNotIn(key, self.path.read_text())
        self.assertEqual(self.store.resolve(identifier).key, key)
        self.assertNotIn(key, repr(self.store.resolve(identifier)))
        restarted = ProfileStore(self.path)
        self.assertEqual(restarted.resolve(identifier).profile.model, "example-text")
        self.assertFalse(restarted.listing()["models"][0]["ready"])

    def test_edit_reuses_key_only_for_the_same_api_base(self):
        saved = self.store.save(profile(auth="key", api_key="service-key"))
        identifier = saved["selected_id"]
        self.assertEqual(self.store.build(profile(id=identifier, auth="key")).key, "service-key")
        changed = profile(id=identifier, auth="key", base_url="https://another.example.org/v1")
        self.assertEqual(self.store.build(changed).key, "")
        self.store.save(changed)
        self.assertEqual(self.store.resolve(identifier).key, "")

    def test_api_address_protocol_and_environment_are_validated(self):
        for values in (
            {"base_url": "https://name@example.org/v1"},
            {"base_url": "http://example.org/v1"},
            {"base_url": "https://example.org/v1/responses", "protocol": "chat"},
            {"base_url": "https://example.org/v1", "auth": "env", "key_env": "OPENAI_API_KEY"},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.store.build(profile(**values))
        native = self.store.build(profile(base_url="https://example.org/responses/"))
        self.assertEqual(native.profile.endpoint, "https://example.org/responses")
        local = self.store.build(profile(base_url="http://127.0.0.1:11434/v1", protocol="chat"))
        self.assertEqual(local.profile.endpoint, "http://127.0.0.1:11434/v1/chat/completions")

    def test_environment_profile_uses_official_base(self):
        with patch.dict("model_profiles.os.environ", {"OPENAI_API_KEY": "environment-test-value"}):
            official = self.store.resolve(ENV_ID)
            self.assertEqual(official.profile.base_url, OPENAI_BASE)
            self.assertEqual(official.key, "environment-test-value")
            self.assertNotIn(official.key, json.dumps(self.store.listing()))

    def test_edit_preserves_existing_profile_preferences(self):
        settings = {"profiles": [profile(id="original", web=True)], "web_model_id": "original"}
        self.path.write_text(json.dumps(settings), encoding="utf-8")
        self.store.save(profile(id="original", label="修改名称"))
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["web_model_id"], "original")
        self.assertTrue(saved["profiles"][0]["web"])
        self.assertEqual(saved["profiles"][0]["label"], "修改名称")

    def test_discovery_reads_ids_from_the_selected_base(self):
        opener = opener_with({"data": [{"id": "qwen:7b"}, {"id": "qwen:7b"}, {"id": ["invalid"]}]})
        with patch("model_api.build_opener", return_value=opener):
            connection = self.store.build(profile(model=""), require_model=False)
            self.assertEqual(connect(connection).list_models(), ["qwen:7b"])
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.org/v1/models")
        self.assertEqual(request.get_method(), "GET")

    def test_connection_test_uses_configured_body_and_accepts_json_reply(self):
        opener = opener_with({"choices": [{"finish_reason": "stop", "message": {"content": "{\"ready\":true}"}}]})
        with patch("model_api.build_opener", return_value=opener):
            connection = self.store.build(profile(
                protocol="chat", images=True, auth="key", api_key="another-test-value",
                max_tokens=768, temperature=0.1, token_parameter="max_completion_tokens",
            ))
            result = probe_connection(connection)
        self.assertEqual(result["checks"], ["结构化输出", "图片输入"])
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.org/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer another-test-value")
        sent = json.loads(request.data)
        self.assertEqual(sent["model"], "example-text")
        self.assertEqual(sent["max_completion_tokens"], 768)
        self.assertEqual(sent["temperature"], 0.1)
        self.assertEqual(sent["response_format"], {"type": "json_object"})
        self.assertEqual(sent["messages"][1]["content"][1]["type"], "image_url")

    def test_unsupported_reply_is_not_marked_as_passing(self):
        opener = opener_with({"choices": [{"finish_reason": "stop", "message": {"content": "OK"}}]})
        with patch("model_api.build_opener", return_value=opener), self.assertRaises(ModelError):
            probe_connection(self.store.build(profile(protocol="chat")))

    def test_truncated_chat_keeps_usage_and_safe_stop_reason_without_response_text(self):
        reply = {"choices": [{"finish_reason": "length", "message": {"content": " ", "reasoning_content": "not-for-logs"}}],
                 "usage": {"prompt_tokens": 2000, "completion_tokens": 6000, "total_tokens": 8000,
                           "completion_tokens_details": {"reasoning_tokens": 5900}}}
        opener = opener_with(reply)
        with patch("model_api.build_opener", return_value=opener):
            client = connect(self.store.build(profile(protocol="chat")))
            with self.assertRaisesRegex(ModelError, "截断"):
                client.create(input=[])
        self.assertEqual(client.last_usage["completion_tokens"], 6000)
        self.assertEqual(client.last_response_meta, {"finish_reason": "length", "content_state": "blank", "reasoning_tokens": 5900})
        self.assertNotIn("not-for-logs", json.dumps(client.last_response_meta))
        opener.open.side_effect = URLError("connection failed")
        with self.assertRaises(ModelError):
            client.create(input=[])
        self.assertEqual(client.last_usage, {})
        self.assertEqual(client.last_response_meta, {})

    def test_explicit_chat_reasoning_is_sent_with_the_output_limit(self):
        opener = opener_with({"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]})
        with patch("model_api.build_opener", return_value=opener):
            client = connect(self.store.build(profile(protocol="chat", reasoning="low", max_tokens=12000)))
            client.create(input=[], max_output_tokens=12000)
        body = json.loads(opener.open.call_args.args[0].data)
        self.assertEqual(body["max_tokens"], 12000)
        self.assertEqual(body["reasoning_effort"], "low")

    def test_clients_use_the_selected_output_limit(self):
        text = "{}"
        for protocol, reply, parameter in (
            ("chat", {"choices": [{"finish_reason": "stop", "message": {"content": text}}]}, "max_tokens"),
            ("responses", {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}, "max_output_tokens"),
        ):
            with self.subTest(protocol=protocol):
                opener = opener_with(reply)
                with patch("model_api.build_opener", return_value=opener):
                    client = connect(self.store.build(profile(protocol=protocol, max_tokens=12000)))
                    client.create(input=[])
                self.assertEqual(json.loads(opener.open.call_args.args[0].data)[parameter], 12000)

    def test_chat_completions_sends_word_text_using_selected_model(self):
        saved = self.store.save(profile(protocol="chat", model="specific-model", json_mode="schema"))
        document = io.BytesIO()
        with zipfile.ZipFile(document, "w") as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>首月 1 元</w:t></w:r></w:p></w:document>')
        encoded = base64.b64encode(document.getvalue()).decode("ascii")
        part = {"type": "input_file", "filename": "attachment.docx", "file_data": "data:application/octet-stream;base64," + encoded}
        output_format = {"type": "json_schema", "name": "sample", "schema": {"type": "object"}}
        opener = opener_with({"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]})
        with patch("model_api.build_opener", return_value=opener):
            client = connect(self.store.resolve(saved["selected_id"]))
            client.create(input=[{"role": "user", "content": [part]}], text={"format": output_format})
        body = json.loads(opener.open.call_args.args[0].data)
        self.assertEqual(body["model"], "specific-model")
        self.assertEqual(body["response_format"]["type"], "json_schema")
        self.assertIn("首月 1 元", body["messages"][-1]["content"])


if __name__ == "__main__":
    unittest.main()
