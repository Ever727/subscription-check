import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import URLError

import app
from chat_agent import analyze_chat
from conversations import ConversationStore
from model_api import ModelError, connect, request_extraction, EXTRACTION_FORMAT, test_connection as probe_connection
from model_profiles import ENV_ID, OPENAI_BASE, ProfileStore
from sessions import Sessions
from test_agent import COMPLETE_TERMS, OFFER, TERMS, client_with, extracted, finding, turn, upload
from test_chat import cited_excerpt


def profile(**changes):
    return {"label": "工作模型", "base_url": "https://example.org/v1", "model": "example-text", "auth": "none", **changes}


def opener_with(*responses):
    opener = Mock()
    opener.open.side_effect = [io.BytesIO(json.dumps(item).encode()) for item in responses]
    return opener


class ProfileTest(unittest.TestCase):
    def setUp(self):
        writer = patch("app.compose_answer", return_value=None)
        writer.start()
        self.addCleanup(writer.stop)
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

    def test_env_profile_and_separate_web_selection(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "environment-test-value"}):
            official = self.store.resolve(ENV_ID)
            self.assertEqual(official.profile.base_url, OPENAI_BASE)
            self.assertTrue(official.profile.web)
            state = self.store.set_web({"id": ENV_ID})
            self.assertEqual(state["web_model_id"], ENV_ID)
            self.assertNotIn(official.key, self.path.read_text())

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

    def test_app_extraction_uses_the_selected_output_limit(self):
        text = json.dumps({"findings": [], "cautions": []})
        for protocol, reply, parameter in (
            ("chat", {"choices": [{"finish_reason": "stop", "message": {"content": text}}]}, "max_tokens"),
            ("responses", {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}, "max_output_tokens"),
        ):
            with self.subTest(protocol=protocol):
                opener = opener_with(reply)
                with patch("model_api.build_opener", return_value=opener):
                    client = connect(self.store.build(profile(protocol=protocol, max_tokens=12000)))
                    request_extraction(client, "Extract supported terms", [], EXTRACTION_FORMAT)
                self.assertEqual(json.loads(opener.open.call_args.args[0].data)[parameter], 12000)

    def test_chat_completions_analyzes_word_text_using_selected_model(self):
        saved = self.store.save(profile(protocol="chat", model="specific-model", json_mode="schema"))
        document = io.BytesIO()
        with zipfile.ZipFile(document, "w") as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>首月 1 元</w:t></w:r></w:p></w:document>')
        output = turn(finding("first_price", "100", "首月 1 元", "F1"))["output"][0]["content"][0]["text"]
        opener = opener_with({"choices": [{"finish_reason": "stop", "message": {"content": output}}]})
        with patch("model_api.build_opener", return_value=opener):
            result = analyze_chat({"attachments": [upload("条款.docx", document.getvalue())], "consent": True},
                                  lambda: connect(self.store.resolve(saved["selected_id"]))).answer
        body = json.loads(opener.open.call_args.args[0].data)
        self.assertEqual(body["model"], "specific-model")
        self.assertEqual(body["response_format"]["type"], "json_schema")
        self.assertIn("首月 1 元", body["messages"][-1]["content"])
        self.assertEqual(result["facts"][0]["values"][0]["sources"][0]["source"], "条款.docx")

    def test_web_tool_can_use_a_separate_model(self):
        url = "https://example.org/terms"
        quote = "关闭后下一期不再扣费。"
        primary = client_with(turn(*COMPLETE_TERMS), extracted(finding("after_cancel", "false", quote, "W1")))
        web = client_with(cited_excerpt(quote, url))
        result = analyze_chat({"message": OFFER + TERMS + "\n" + url, "consent": True}, lambda: primary, lambda _: web).answer
        self.assertEqual(primary.create.call_count, 2)
        self.assertTrue(all("tools" not in call.kwargs for call in primary.create.call_args_list))
        self.assertIn("tools", web.create.call_args.kwargs)
        self.assertEqual(result["search"]["status"], "complete")

    def test_preview_binds_web_recipient_and_saves_cited_results(self):
        primary_id = self.store.save(profile(protocol="chat"))["selected_id"]
        web_id = self.store.save(profile(model="search-model", web=True, base_url="https://search.example.org/v1"))["selected_id"]
        self.store.set_web({"id": web_id})
        history = ConversationStore(self.path.parent / "history.sqlite3")
        history.initialize()
        sessions = Sessions(history)
        url = "https://example.org/terms"
        quote = "订阅首月 9 元。"
        primary = client_with(turn(), extracted(finding("first_price", "900", quote, "W1")))
        web = client_with(cited_excerpt(quote, url))
        connections = []

        def connection_client(connection):
            connections.append(connection.profile.endpoint)
            return primary if connection.profile.id == primary_id else web

        with patch("app.PROFILES", self.store), patch("app.SESSIONS", sessions), patch("app.connect", side_effect=connection_client):
            preview = app.preview_request({
                "conversation_id": "f" * 32, "after_turn": 0, "revision": 0,
                "message": url, "model_id": primary_id,
            })
            self.assertEqual(preview["web_recipient"], "https://search.example.org/v1/responses")
            self.store.save(profile(id=web_id, model="changed", web=True, base_url="https://changed.example.org/v1"))
            sent = app.chat_request({"preview_id": preview["preview_id"], "consent": True, "model_id": primary_id})
        self.assertEqual(connections, ["https://example.org/v1/chat/completions", "https://search.example.org/v1/responses"])
        self.assertEqual(sent["answer"]["search"]["status"], "complete")
        self.assertTrue(sent["saved"])
        self.assertEqual(history.read("f" * 32)["turns"][0]["answer"], sent["answer"])

    def test_default_web_tool_works_with_chat_and_is_bound_before_send(self):
        identifier = self.store.save(profile(protocol="chat"))["selected_id"]
        history = ConversationStore(self.path.parent / "history.sqlite3")
        history.initialize()
        sessions = Sessions(history)
        url, quote = "https://example.org/terms", "订阅首月 9 元。"
        page = {"url": url, "title": "公开订阅条款", "text": quote}
        result = {"status": "complete", "pages": [page], "results": []}
        client = client_with(turn(), extracted(finding("first_price", "900", quote, "W1")))
        with patch("app.PROFILES", self.store), patch("app.SESSIONS", sessions), \
                patch("app.connect", return_value=client) as connection, \
                patch("app.search_public_web", return_value=result) as web:
            preview = app.preview_request({"conversation_id": "e" * 32, "after_turn": 0, "revision": 0,
                                           "message": url, "model_id": identifier})
            self.assertEqual(preview["web_mode"], "builtin")
            web.assert_not_called()
            connection.assert_not_called()
            # A later settings change cannot change the destination of this preview.
            alternate = self.store.save(profile(model="search-model", web=True))["selected_id"]
            self.store.set_web({"id": alternate})
            sent = app.chat_request({"preview_id": preview["preview_id"], "consent": True, "model_id": identifier})
        connection.assert_called_once()
        web.assert_called_once()
        self.assertEqual(web.call_args.kwargs["links"], [url])
        self.assertEqual(client.create.call_count, 2)
        self.assertTrue(all("tools" not in call.kwargs for call in client.create.call_args_list))
        source = sent["answer"]["facts"][0]["values"][0]["sources"][0]
        self.assertEqual(source["quote"], quote)
        self.assertEqual(source["url"], url)
        self.assertTrue(source["requires_review"])
        self.assertEqual(history.read("e" * 32)["turns"][0]["answer"]["search"]["status"], "complete")


if __name__ == "__main__":
    unittest.main()
