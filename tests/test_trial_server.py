"""Run the separate trial over loopback with a synthetic model and no external tools."""

from http.client import HTTPConnection
import json
import threading
import time
import unittest
from unittest.mock import Mock, patch

from model_api import ModelError
from model_profiles import Connection, Profile
from test_agent import client_with, turn, upload
from test_model_calculation_flow import intake, QUESTION, response, calculation
from trial_server import TrialServer, TrialModel, validate_origin


class TrialTests(unittest.TestCase):
    def setUp(self):
        self.client = client_with(intake(), response(calculations=[calculation()]),
                                  response([{"text": "使用半年共124元。", "citations": ["C1", "R1"]}]))
        self.factory = Mock(return_value=self.client)
        self.connection = Connection(Profile("trial", "试用", "https://model.example/v1", "example"), "synthetic-test-only")
        self.server = TrialServer(0, self.connection, ["first", "second"], 1, factory=self.factory)
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(.02), daemon=True)
        self.thread.start()
        self.preview = {"model_id": "trial", "conversation_id": "a"*32, "revision": 0, "after_turn": 0, "message": QUESTION}

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(2)
        self.server.server_close()

    def request(self, path, data=None, cookie="", status=200, origin=None):
        headers = {"Content-Type": "application/json", "Cookie": cookie}
        if data is not None:
            headers["Origin"] = origin if origin is not None else self.server.origin
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)
        try:
            conn.request("GET" if data is None else "POST", path, None if data is None else json.dumps(data), headers)
            result = conn.getresponse()
            body = result.read().decode("utf-8")
            self.assertEqual(result.status, status, body[:256])
            self.assertNotIn(self.connection.key, body)
            if path == "/api/login" and status == 200:
                cookie = result.getheader("Set-Cookie")
                self.assertIn("HttpOnly", cookie)
                self.assertIn("SameSite=Strict", cookie)
                return cookie.partition(";")[0]
            return json.loads(body) if path.startswith("/api/") else body
        finally:
            conn.close()

    def login(self, code="first"):
        return self.request("/api/login", {"code": code})

    def send(self, cookie, preview):
        started = self.request("/api/chat/start", {"preview_id": preview["preview_id"], "model_id": "trial", "consent": True}, cookie)
        self.assertEqual(started["remaining_turns"], 0)
        path = "/api/jobs/" + started["job_id"]
        for _ in range(100):
            job = self.request(path, cookie=cookie)
            if job["status"] != "running":
                self.assertEqual(job["status"], "complete", job)
                return path, job["result"]
            time.sleep(.01)
        self.fail("Trial did not finish")

    def test_login_is_required_and_host_credentials_cannot_be_configured(self):
        self.assertIn("invite-form", self.request("/"))
        self.request("/api/config", status=401)
        self.request("/api/login", {"code": "first"}, status=403, origin="https://other.example")
        self.request("/api/login", {"code": "wrong"}, status=401)
        self.request("/api/preview", self.preview, status=401)
        cookie = self.login()
        config = self.request("/api/config", cookie=cookie)
        self.assertEqual(set(config["file_types"]), {".txt", ".md"})
        self.assertEqual([r["id"] for r in config["models"]], ["trial"])
        self.assertIn("chat-workspace", self.request("/", cookie=cookie))
        for path in ["/api/chat", "/api/models/save", "/api/models/test", "/api/models/discover", "/api/models/web"]:
            self.request(path, {}, cookie, 404)
        self.request("/api/preview", dict(self.preview, attachments=[upload("input.pdf", b"text")]), cookie, 400)
        self.request("/api/preview", dict(self.preview, model_id="other"), cookie, 400)
        self.request("/api/logout", {}, cookie)
        self.request("/api/config", cookie=cookie, status=401)
        self.factory.assert_not_called()

    def test_consent_history_job_and_file_are_isolated_and_delete_removes_job(self):
        first, other = self.login(), self.login("second")
        payload = dict(self.preview, attachments=[upload("material.txt", b"example")])
        preview = self.request("/api/preview", payload, first)
        self.assertEqual(preview["web_mode"], "disabled")
        self.assertIn("内存", preview["storage_notice"])
        start = {"model_id": "trial", "preview_id": preview["preview_id"]}
        self.request("/api/chat/start", start, first, 400)
        self.request("/api/chat/start", dict(start, consent=True), other, 409)
        self.factory.assert_not_called()
        path, result = self.send(first, preview)
        self.assertEqual(result["answer"]["calculations"][0]["result"], "124.00")
        self.assertEqual(result["answer"]["reply"]["status"], "complete")
        history = "/api/conversations/" + payload["conversation_id"]
        self.assertEqual(self.request("/api/conversations", cookie=other)["conversations"], [])
        for url in (path, history, history + "/1/1"):
            self.request(url, cookie=other, status=404)
        self.request("/api/logout", {}, first)
        again = self.login()
        self.request("/api/preview", self.preview, again, 429)
        self.assertEqual(self.request(history, cookie=again)["turns"][0]["message"], QUESTION)
        self.assertEqual(self.request("/api/config", cookie=again)["remaining_turns"], 0)
        self.request("/api/conversations/delete", {"conversation_id": payload["conversation_id"], "revision": result["revision"]}, again)
        self.request(path, cookie=again, status=404)
        self.assertEqual(self.request("/api/conversations", cookie=again)["conversations"], [])
        self.assertEqual(self.client.create.call_count, 3)

    def test_trial_cannot_trigger_web_tools_even_with_an_explicit_link(self):
        self.factory.return_value = client_with(turn(search_requested=True, allow_web=True, service="Example"))
        cookie = self.login()
        with patch("app.search_public_web") as tool, patch("chat_agent.search_public_terms") as other:
            preview = self.request("/api/preview", dict(self.preview, message="查 https://example.org/terms 的订阅费"), cookie)
            _, result = self.send(cookie, preview)
            self.assertEqual(result["answer"]["search"]["status"], "disabled")
            tool.assert_not_called()
            other.assert_not_called()

    def test_trial_limits_provider_requests_and_checks_proxy_origin(self):
        client = TrialModel(Mock())
        for _ in range(4):
            client.create()
        with self.assertRaises(ModelError):
            client.create()
        self.assertEqual(client.client.create.call_count, 4)
        self.assertEqual(validate_origin("https://trial.example"), "trial.example")
        for origin in ("http://trial.example", "https://a:b@trial.example", "https://trial.example/path"):
            with self.assertRaises(ValueError):
                validate_origin(origin)
