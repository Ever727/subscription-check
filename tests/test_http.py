"""Real loopback HTTP tests with a fake provider and an isolated database."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import app
from conversations import ConversationStore
from sessions import Sessions
from model_profiles import ProfileStore
from mock_app import MockClient


class HttpTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="subscription-http-")
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        history = ConversationStore(root / "history.sqlite3")
        history.initialize()
        profiles = ProfileStore(root / "models.json")
        profiles.save({"model": "fake", "base_url": "http://127.0.0.1:1/mock", "auth": "none", "protocol": "chat", "images": True})
        self.client = MockClient()
        for target, value in (("app.HISTORY", history), ("app.SESSIONS", Sessions(history)), ("app.PROFILES", profiles)):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("app.connect", return_value=self.client)
        self.connect = patcher.start()
        self.addCleanup(patcher.stop)
        self.server = app.LocalServer(("127.0.0.1", 0), app.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.port = self.server.server_port

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)

    def request(self, path, data=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.request("GET" if data is None else "POST", path,
                               body=None if data is None else json.dumps(data),
                               headers=headers or {"Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_http_preview_send_save_read_delete(self):
        identifier = "c" * 32
        status, preview = self.request("/api/preview", {"conversation_id": identifier, "after_turn": 0, "revision": 0,
                                  "message": "自动续费已关闭。关闭自动续费后本期会员权益继续有效。"})
        self.assertEqual(status, 200)
        self.connect.assert_not_called()
        status, sent = self.request("/api/chat", {"preview_id": preview["preview_id"], "consent": True})
        self.assertEqual(status, 200)
        self.assertTrue(sent["saved"])
        self.assertEqual([row["id"] for row in self.request("/api/conversations")[1]["conversations"]], [identifier])
        status, saved = self.request("/api/conversations/save", {"conversation_id": identifier, "revision": sent["revision"], "confirmed": True})
        self.assertEqual(status, 200)
        self.assertTrue(self.request("/api/conversations/" + identifier)[1]["saved"])
        self.assertEqual(self.request("/api/conversations/delete", {"conversation_id": identifier, "revision": saved["revision"]})[0], 200)
        self.assertEqual(self.request("/api/conversations/" + identifier)[0], 410)
        self.assertEqual(self.request("/api/conversations")[1]["conversations"], [])

    def test_thirty_wrong_content_types_return_415_not_connection_reset(self):
        for _ in range(30):
            status, _ = self.request("/api/preview", {"message": "a" * 300}, {"Content-Type": "text/plain"})
            self.assertEqual(status, 415)
        self.connect.assert_not_called()

    def test_cross_origin_and_unpreviewed_requests_never_call_provider(self):
        self.assertEqual(self.request("/api/preview", {"message": "sample"}, {"Content-Type": "application/json", "Origin": "https://example.invalid"})[0], 403)
        self.assertEqual(self.request("/api/chat", {"message": "sample", "consent": True})[0], 409)
        self.connect.assert_not_called()
