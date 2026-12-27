"""Offline public model selection and credential boundary checks."""
import io
import json
import socket
import unittest
from unittest.mock import patch

from conversations import HistoryError
from model_api import ModelError
from public_trial.models import VisitorModels, model_settings
from tests.test_v3_service import response


HOSTED = {"SUBSCRIPTION_TRIAL_API_KEY": "hosted-fixture-credential"}
PERSONAL = {"mode": "personal", "base_url": "https://api.openai.com/v1", "model": "example",
            "protocol": "responses", "images": False, "api_key": "personal-fixture-credential"}
SAVE, TEST = "/api/cloud/model", "/api/cloud/test"


def dns(*addresses):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in addresses]


class PublicModelsTests(unittest.TestCase):
    def test_hosted_and_personal_do_not_share_keys_or_history_identity(self):
        settings = model_settings(HOSTED)
        first, other = VisitorModels(settings), VisitorModels(settings)
        hosted = first.config()
        self.assertTrue(hosted["has_key"] and hosted["images"] and hosted["fast_review"])
        self.assertEqual(hosted["model"], "DeepSeek-V4.1-Flash-1017-EV")
        self.assertEqual(hosted["recipient"], "https://llmapi.paratera.com/v1/chat/completions")
        self.assertEqual(first.client().profile.reasoning, "low")
        self.assertEqual(first.client().profile.max_tokens, 6000)
        personal = first.action(SAVE, PERSONAL)
        self.assertNotEqual(personal["custom_id"], hosted["custom_id"])
        self.assertEqual(personal["recipient"], PERSONAL["base_url"] + "/responses")
        self.assertFalse(personal["images"] or personal["fast_review"])
        self.assertEqual(other.config(), hosted)
        self.assertEqual(first.client().key, PERSONAL["api_key"])
        self.assertEqual(first.action(SAVE, {"mode": "hosted"})["custom_id"], hosted["custom_id"])
        self.assertEqual(first.client().key, HOSTED["SUBSCRIPTION_TRIAL_API_KEY"])
        self.assertEqual(first.action(SAVE, {"mode": "personal"}), personal)
        replacement = first.action(SAVE, {**PERSONAL, "api_key": "different-credential"})
        self.assertNotEqual(replacement["custom_id"], personal["custom_id"])
        self.assertEqual(first.action(SAVE, {"mode": "forget"}), hosted)
        self.assertIsNone(first.personal)
        for item in (HOSTED["SUBSCRIPTION_TRIAL_API_KEY"], PERSONAL["api_key"], "different-credential"):
            self.assertNotIn(item, repr((settings, first, hosted, personal, replacement)))

    def test_personal_only_never_falls_back_to_environment_secrets(self):
        settings = model_settings({"OPENAI_API_KEY": "local-only", "SUBSCRIPTION_MODEL_PARATERA": "local-only"})
        visitor = VisitorModels(settings)
        initial = visitor.config()
        self.assertFalse(initial["has_key"])
        self.assertEqual(initial["cloud_model"]["mode"], "personal")
        self.assertIsNone(initial["cloud_model"]["hosted"])
        with self.assertRaises(HistoryError):
            visitor.client()
        for mode in ("hosted", "personal"):
            with self.assertRaises(ValueError):
                visitor.action(SAVE, {"mode": mode})
        visitor.action(SAVE, PERSONAL)
        self.assertEqual(visitor.action(SAVE, {"mode": "forget"}), initial)

    def test_operator_overrides_and_public_https_bases_only(self):
        env = {**HOSTED, "PUBLIC_MODEL_BASE_URL": "https://api.example.org/v2/",
               "PUBLIC_MODEL_PROTOCOL": "responses", "PUBLIC_MODEL_ID": "custom", "PUBLIC_MODEL_IMAGES": "false",
               "PUBLIC_MODEL_ENDPOINTS": " https://api.example.org/v1/ , https://api.example.org/v1"}
        visitor = VisitorModels(model_settings(env))
        self.assertEqual(visitor.config()["recipient"], "https://api.example.org/v2/responses")
        self.assertFalse(visitor.config()["images"] or visitor.config()["fast_review"])
        self.assertEqual(visitor.config()["cloud_model"]["endpoints"], ["https://api.example.org/v1"])
        with self.assertRaises(ValueError):
            visitor.action(SAVE, PERSONAL)
        hosted_only = VisitorModels(model_settings({**HOSTED, "PUBLIC_MODEL_ENDPOINTS": ""}))
        self.assertFalse(hosted_only.config()["cloud_model"]["endpoints"])
        with self.assertRaises(ValueError):
            hosted_only.action(SAVE, PERSONAL)
        with self.assertRaises(ValueError):
            model_settings({"PUBLIC_MODEL_ENDPOINTS": ""})
        for base in ("http://localhost:11434/v1", "https://10.0.0.1/v1", "https://svc.internal/v1",
                     "https://user@api.example.org", "https://api.example.org:8443", "https://api.example.org/a/../b",
                     "https://api.example.org?secret", "https://api.example.org/responses"):
            for name in ("PUBLIC_MODEL_BASE_URL", "PUBLIC_MODEL_ENDPOINTS"):
                with self.subTest(name=name, base=base), self.assertRaises(ValueError):
                    model_settings({**HOSTED, name: base})

    def test_reject_auth_overrides_and_mutated_destinations_atomically(self):
        visitor = VisitorModels(model_settings(HOSTED))
        before = visitor.action(SAVE, PERSONAL)
        with patch("model_api.ModelClient.request") as wire:
            for changes in ({"auth": "env", "key_env": "SUBSCRIPTION_TRIAL_API_KEY"}, {"auth": "none"},
                            {"api_key": ""}, {"api_key": "test\nbad"}, {"api_key": "x" * 2049},
                            {"max_tokens": 32000}, {"model": PERSONAL["api_key"]}, {"images": 1}, {"model": "\ud800"},
                            {"base_url": "https://api.openai.com/v1/chat/completions"},
                            {"base_url": "https://api.openai.com/v1?q=foo"},
                            {"base_url": "https://elsewhere.example.org/v1"}, {"mode": "hosted"}):
                for path in (SAVE, TEST):
                    with self.subTest(fields=tuple(changes), path=path), self.assertRaises(ValueError):
                        visitor.action(path, {**PERSONAL, **changes})
            for mode in ("personal", "hosted"):
                with self.assertRaises(ValueError):
                    visitor.action(TEST, {"mode": mode})
            self.assertEqual(visitor.config(), before)
            wire.assert_not_called()

    def test_probe_only_sends_fixed_data_and_never_changes_selection(self):
        visitor = VisitorModels(model_settings(HOSTED))
        before = visitor.config()
        data = {**PERSONAL, "protocol": "chat", "images": True}
        del data["mode"]
        with patch("model_api.ModelClient.request", autospec=True, return_value=response({"ready": True})) as call:
            result = visitor.action(TEST, data)
            self.assertTrue(result["ok"])
            self.assertEqual(set(result), {"ok", "message"})
            client, url, body = call.call_args.args
            self.assertEqual(client.key, PERSONAL["api_key"])
            self.assertEqual(url, PERSONAL["base_url"] + "/chat/completions")
            self.assertEqual(body["max_tokens"], 1000)
            self.assertNotIn("tools", body)
            self.assertIn("data:image/png", str(body))
            self.assertNotIn(PERSONAL["api_key"], str(body))
        with patch("model_api.ModelClient.request", return_value={**response({"ready": True}), "usage": {}}):
            with self.assertRaises(ModelError):
                visitor.action(TEST, data)
        self.assertEqual(visitor.config(), before)

    def test_dns_and_tls_are_bound_to_whitelisted_endpoint_without_redirects(self):
        visitor = VisitorModels(model_settings(HOSTED))
        with patch("socket.getaddrinfo", return_value=dns("1.1.1.1", "127.0.0.1")), patch("socket.socket") as wire:
            with self.assertRaises(ModelError):
                visitor.action(TEST, PERSONAL)
            wire.assert_not_called()
        with patch("socket.getaddrinfo", return_value=dns("1.1.1.1")) as lookup, patch("socket.socket") as wire, \
                patch("ssl.SSLContext.wrap_socket") as tls:
            with self.assertRaises(ModelError):
                visitor.client().request(PERSONAL["base_url"], {})
            lookup.assert_not_called()
            tls.return_value.makefile.return_value = io.BytesIO(
                b"HTTP/1.1 307 Temporary Redirect\r\nLocation: https://other.example.org/\r\nContent-Length: 0\r\n\r\n")
            with self.assertRaises(ModelError) as error:
                visitor.action(TEST, PERSONAL)
            lookup.assert_called_once_with("api.openai.com", 443, type=socket.SOCK_STREAM)
            wire.return_value.connect.assert_called_once_with(("1.1.1.1", 443))
            self.assertEqual(tls.call_args.kwargs["server_hostname"], "api.openai.com")
            request = b"".join(c.args[0] for c in tls.return_value.sendall.call_args_list)
            self.assertIn(b"POST /v1/responses ", request)
            self.assertIn(b"Authorization: Bearer personal-fixture-credential", request)
            self.assertNotIn(b"hosted-fixture-credential", request)
            self.assertNotIn(PERSONAL["api_key"], str(error.exception))

    def test_pinned_post_handles_a_successful_responses_probe(self):
        body = json.dumps({"status": "completed", "usage": {"total_tokens": 3}, "output": [
            {"type": "message", "content": [{"type": "output_text", "text": '{"ready":true}'}]}
        ]}).encode()
        with patch("socket.getaddrinfo", return_value=dns("1.1.1.1")), patch("socket.socket"), \
                patch("ssl.SSLContext.wrap_socket") as tls:
            tls.return_value.makefile.return_value = io.BytesIO(
                b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
            visitor = VisitorModels(model_settings({}))
            self.assertTrue(visitor.action(TEST, PERSONAL)["ok"])
            self.assertIsNone(visitor.selected)


if __name__ == "__main__":
    unittest.main()
