"""Offline invitation tests using an ephemeral loopback service and synthetic responses."""

from base64 import b64encode
from http.client import HTTPConnection
import json
from threading import Thread
import time
import unittest
from unittest.mock import Mock

from agent.v3.demo import DemoClient, STEPS
from model_profiles import Connection, read_profile
from providers.custom import CustomClient
from trial_server import TrialServer, validate_origin


def upload(name, text):
    return {"name": name, "data": b64encode(text.encode()).decode()}


def target(session):
    return {k: session[k] for k in ("id", "revision")}


def payload(session, index=0):
    file = "offer.txt" if not index else "standard.md"
    return dict(target(session), demo=False, message=STEPS[index]["message"], history_selection=[1] if index else [],
                attachments=[upload(file, STEPS[index]["material"])])


def grant(preview, consent=True):
    return dict(target(preview), preview_id=preview["preview_id"], consent=consent)


class TrialTests(unittest.TestCase):
    def setUp(self):
        profile = read_profile(dict(protocol="chat", base_url="https://model.example/v1", model="example",
                                    images=False, pdf=False, max_tokens=6000), "trial")
        self.connection = Connection(profile, "synthetic-test-only")
        self.transport = Mock(side_effect=lambda url, body, timeout: DemoClient().complete(
            body["messages"], tools=body.get("tools", []), max_tokens=body["max_tokens"], timeout=timeout))
        self.server = TrialServer(0, self.connection, ["first", "second"], 2,
                                  factory=lambda c: CustomClient(c, transport=self.transport))
        self.thread = Thread(target=lambda: self.server.serve_forever(.02), daemon=True)
        self.thread.start()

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
            self.assertEqual(result.getheader("Cache-Control"), "no-store")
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

    def send(self, cookie, preview, remaining):
        started = self.request("/api/start", grant(preview), cookie)
        self.assertEqual(started["remaining_turns"], remaining)
        path = "/api/jobs/" + started["job_id"]
        for _ in range(100):
            job = self.request(path, cookie=cookie)
            if job["status"] != "running":
                self.assertEqual(job["status"], "complete", job.get("message"))
                return path, job["result"]
            time.sleep(.01)
        self.fail("Trial did not finish")

    def test_login_is_required_and_host_settings_unavailable(self):
        self.assertIn("invite-form", self.request("/"))
        self.request("/app.js", status=404)
        self.request("/api/config", status=401)
        self.request("/api/login", {"code": "first"}, status=403, origin="https://other.example")
        self.request("/api/login", {"code": "wrong"}, status=401)
        self.request("/api/preview", {}, status=401)
        expired = self.login()
        cookie = self.login()
        self.request("/api/config", cookie=expired, status=401)
        config = self.request("/api/config", cookie=cookie)
        self.assertTrue(config["trial"])
        self.assertFalse(config["allow_models"] or config["allow_web"])
        self.assertNotIn("models", config)
        self.assertEqual(set(config["file_types"]), {".txt", ".md"})
        self.assertIn("id=\"composer\"", self.request("/", cookie=cookie))
        for path in ["models/save", "models/test", "models/discover", "models/web", "key", "approve", "save"]:
            self.request("/api/" + path, {}, cookie, 404)
        for temporary in (True, False, "false"):
            self.request("/api/new", {"temporary": temporary}, cookie, 403)
        self.request("/api/logout", {}, cookie)
        self.request("/api/config", cookie=cookie, status=401)
        self.transport.assert_not_called()

    def test_trial_limits_material_and_disables_search_even_with_an_explicit_link(self):
        cookie = self.login()
        data = payload(self.request("/api/new", {}, cookie))
        for changes in ({"attachments": [upload("offer.pdf", "text")]},
                        {"attachments": [upload("offer.txt", "a" * 16385)]},
                        {"attachments": data["attachments"] * 2}, {"message": "a" * 8001},
                        {"demo": True}, {"model_id": "other"}):
            self.request("/api/preview", data | changes, cookie, 400)
        self.request("/api/preview", dict(data, scope={"web": True}), cookie, 403)
        link = dict(data, message="查 https://example.org/terms 的订阅费", auto_web=True)
        preview = self.request("/api/preview", link, cookie)
        self.assertFalse(preview["scope"]["web"])
        self.assertEqual(preview["search_recipient"], "")
        self.assertEqual(preview["budget"]["searches"], 0)
        self.assertEqual(preview["budget"]["calls"], 6)
        self.assertEqual(preview["budget"]["output_tokens"], 6000)
        self.assertIn("内存", preview["storage_notice"])
        self.request("/api/start", grant(preview, False), cookie, 400)
        self.request("/api/start", grant(preview), cookie, 409)
        self.assertEqual(self.request("/api/config", cookie=cookie)["remaining_turns"], 2)
        self.transport.assert_not_called()

    def test_isolated_in_memory_history_quota_and_deletion(self):
        first, other = self.login(), self.login("second")
        session = self.request("/api/new", {}, first)
        history = "/api/conversations/" + session["id"]
        preview = self.request("/api/preview", payload(session), first)
        self.request("/api/start", grant(preview), other, 404)
        self.transport.assert_not_called()
        path, result = self.send(first, preview, 1)
        self.assertTrue(result["saved"])
        self.assertIn("48", result["turns"][0]["result"]["answer"])
        self.assertEqual(self.request("/api/conversations", cookie=other)["conversations"], [])
        for url in (path, history, "/api/tasks?session=" + session["id"]):
            self.request(url, cookie=other, status=404)
        self.request("/api/end", target(result), first)
        self.request("/api/logout", {}, first)
        again = self.login()
        loaded = self.request(history, cookie=again)
        self.assertEqual(loaded["turns"][0]["materials"][0]["content"], STEPS[0]["material"])
        self.assertEqual(self.request("/api/config", cookie=again)["remaining_turns"], 1)
        data = payload(loaded, 1)
        path, result = self.send(again, self.request("/api/preview", data, again), 0)
        self.assertIn("183", result["turns"][-1]["result"]["answer"])
        self.request("/api/preview", payload(result), again, 429)
        self.assertEqual(self.request("/api/config", cookie=other)["remaining_turns"], 2)
        self.request("/api/delete", target(result), again)
        self.request(path, cookie=again, status=404)
        self.request(history, cookie=again, status=404)
        self.assertEqual(self.request("/api/conversations", cookie=again)["conversations"], [])
        self.assertLessEqual(self.transport.call_count, 12)
        for call in self.transport.call_args_list:
            self.assertEqual(call.args[0], self.connection.profile.endpoint)
            self.assertLessEqual(call.args[1]["max_tokens"], 6000)
        with self.server.guests["first"].history.connection() as db:
            self.assertFalse(any(row["file"] for row in db.execute("PRAGMA database_list")))
            self.assertEqual(db.execute("SELECT count(*) FROM v3_sources").fetchone()[0], 0)

    def test_refreshes_reclaim_unsent_drafts_and_replace_old_preview(self):
        cookie = self.login()
        guest = self.server.guests["first"]
        first = guest.new()
        preview = self.request("/api/preview", payload(first), cookie)
        for _ in range(40):
            guest.new()
        self.assertLessEqual(len(guest.sessions), 40)
        self.assertIn(first["id"], guest.sessions)
        self.request("/api/preview", payload(guest.new()), cookie)
        self.request("/api/start", grant(preview), cookie, 409)
        self.transport.assert_not_called()

    def test_proxy_origin_must_be_a_bare_https_origin(self):
        self.assertEqual(validate_origin("https://trial.example"), "trial.example")
        for origin in ("http://trial.example", "https://a:b@trial.example", "https://trial.example/path"):
            with self.assertRaises(ValueError):
                validate_origin(origin)
