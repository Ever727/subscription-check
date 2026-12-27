"""End-to-end WSGI requests. Synthetic model replies, no external traffic."""
from http.cookies import SimpleCookie
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from agent.v3.demo import DemoClient
from conversations import HistoryError
from model_api import PROBE_IMAGE
from public_trial.server import IDLE, MAX_REQUEST, PublicApp, origin_for
from tests.test_auto_web import NATURAL, PAGE, REQUEST, PublicWeb
from tests.test_custom_models import completed
from tests.test_public_models import HOSTED, PERSONAL, SAVE
from tests.test_v3_runtime import Wire, YES, packet, tool
from tests.test_v3_service import fixture, ident

DOMAIN = "trial.example.org"
ORIGIN = "https://" + DOMAIN


class Browser:
    def __init__(self, app):
        self.app = app
        self.cookies = SimpleCookie()

    def call(self, path="/api/config", data=None, expected=200, **extra):
        body = json.dumps(data).encode() if data is not None else b""
        env = {"REQUEST_METHOD": "GET" if data is None else "POST", "PATH_INFO": path,
               "HTTP_HOST": DOMAIN, "HTTP_ORIGIN": ORIGIN, "REMOTE_ADDR": "127.0.0.1",
               "HTTP_COOKIE": "; ".join(c.key + "=" + c.value for c in self.cookies.values()),
               "CONTENT_TYPE": "application/json", "wsgi.input": BytesIO(body),
               "CONTENT_LENGTH": str(len(body)), **extra}
        result = []
        raw = b"".join(self.app(env, lambda status, headers: result.extend([int(status.split()[0]), headers])))
        status, self.headers = result
        if status != expected:
            raise AssertionError((status, expected, raw[:250]))
        for name, value in self.headers:
            if name == "Set-Cookie":
                self.cookies.load(value)
        return json.loads(raw)

    def draft(self):
        return {**fixture(self.call("/api/new", {})), "demo": False}

    def grant(self, data):
        preview = self.call("/api/preview", data)
        return {**ident(preview), "preview_id": preview["preview_id"], "consent": True}

    def wait_for(self, job, status):
        deadline = monotonic() + 3
        while monotonic() < deadline:
            state = self.call("/api/jobs/" + job["job_id"])
            if state["status"] == status:
                return state
            if state["status"] != "running":
                raise AssertionError(state)
            sleep(.01)
        raise AssertionError("job timeout")

    def finish(self, job):
        return self.wait_for(job, "complete")["result"]


class PublicServiceTests(unittest.TestCase):
    def setUp(self):
        self.now = 10
        self.mock = patch("public_trial.models.VisitorModels.client", side_effect=DemoClient)
        self.client = self.mock.start()
        self.addCleanup(self.mock.stop)

    def app(self, env=HOSTED, origin=ORIGIN, **more):
        app = PublicApp({**env, **more}, origin=origin, clock=lambda: self.now)
        self.addCleanup(app.close)
        return app

    def test_public_domain_bootstrap_health_and_host_only_session(self):
        railway = {"RAILWAY_ENVIRONMENT_ID": "test"}
        self.assertEqual(origin_for({}, 8772), "http://127.0.0.1:8772")
        self.assertIsNone(origin_for(railway, 8080))
        self.assertEqual(origin_for({**railway, "RAILWAY_PUBLIC_DOMAIN": DOMAIN}, 8080), ORIGIN)
        for value in ("http://example.org", ORIGIN + "/x", "https://user@example.org"):
            with self.assertRaises(ValueError):
                origin_for({"PUBLIC_ORIGIN": value}, 8080)
        first = Browser(self.app(origin=None))
        self.assertTrue(first.call("/healthz", HTTP_HOST="healthcheck.railway.app")["ok"])
        first.call(expected=403)
        b = Browser(self.app())
        b.call("/api/new", {}, 401)
        b.call(expected=403, HTTP_HOST="elsewhere.example.org")
        cfg = b.call()
        self.assertTrue(cfg["public_trial"] and cfg["allow_web"])
        self.assertNotIn(HOSTED["SUBSCRIPTION_TRIAL_API_KEY"], str(cfg))
        sid = b.cookies["__Host-sub-sid"]
        self.assertTrue(sid["httponly"] and sid["secure"] and sid["samesite"] == "Strict")
        self.assertEqual(sid["max-age"], str(IDLE))
        self.assertFalse(sid["domain"])
        for name in ("models", "key", "demo", "reports", "stats"):
            b.call("/api/" + name, {}, 404)
        b.call("/api/new", {}, 403, HTTP_ORIGIN="")
        b.call("/api/new", {}, 403, HTTP_SEC_FETCH_SITE="cross-site")
        b.call("/api/new", {}, 415, CONTENT_TYPE="text/plain")
        b.call("/api/preview", {}, 413, CONTENT_LENGTH=str(MAX_REQUEST + 1))
        b.call("/api/preview", {**b.draft(), "demo": True}, 403)

    def test_private_preview_change_model_and_refund_before_start(self):
        app = self.app()
        b = Browser(app)
        b.call()
        data = b.draft()
        grant = b.grant(data)
        self.assertGreater(app.capacity.used, 0)
        personal = b.call(SAVE, PERSONAL)
        self.assertNotIn(PERSONAL["api_key"], str(personal))
        self.assertEqual(app.capacity.used, 0)
        b.call("/api/start", grant, 409)
        b.call("/api/start", {**b.grant(data), "consent": False}, 400)
        self.assertEqual(app.usage.report()["starts"], 0)
        self.client.assert_not_called()
        grant = b.grant(data)
        job = b.call("/api/start", grant)
        b.call("/api/start", grant, 409)
        self.assertEqual(job["quota"], {"hosted_left": 5, "personal_left": 19})
        session = b.finish(job)
        b.call("/api/delete", ident(session))
        self.assertEqual(app.capacity.used, 0)
        self.assertEqual(app.usage.report()["personal"], 1)

    def test_visitor_isolation_feedback_clear_and_quota_survives_restart(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = str(Path(tmp.name) / "trial.db")
        settings = dict(PUBLIC_USAGE_DB=path, PUBLIC_HOSTED_DAILY=1, PUBLIC_IP_DAILY=2)
        app = self.app(**settings)
        a, b = Browser(app), Browser(app)
        a.call()
        b.call()
        data = a.draft()
        sid = data["id"]
        job = a.call("/api/start", a.grant(data))
        session = a.finish(job)
        self.assertIn("48", session["turns"][0]["result"]["answer"])
        self.assertEqual(b.call("/api/conversations")["conversations"], [])
        b.call("/api/conversations/" + sid, expected=404)
        b.call("/api/jobs/" + job["job_id"], expected=404)
        feedback = {"id": sid, "turn": 1, "solved": True, "comment": "例子清晰"}
        b.call("/api/cloud/feedback", feedback, 404)
        a.call("/api/cloud/feedback", feedback)
        self.assertEqual(app.usage.report()["solved"], 1)
        a.call("/api/preview", a.draft(), 429)
        a.call(SAVE, PERSONAL)
        self.assertFalse(b.call()["cloud_model"]["personal"])
        a.call("/api/cloud/clear", {})
        self.assertEqual(len([1 for k, _ in a.headers if k == "Set-Cookie"]), 1)
        a.call("/api/conversations", expected=401)
        self.assertEqual(a.call()["quota"]["hosted_left"], 0)
        self.assertEqual(a.call("/api/conversations")["conversations"], [])
        self.assertFalse(a.call()["cloud_model"]["personal"])
        self.assertEqual(app.capacity.used, 0)
        a.app = self.app(**settings)
        self.assertEqual(a.call()["quota"]["hosted_left"], 0)
        self.assertEqual(a.app.usage.report()["feedback"], 1)
        for secret in (data["message"], sid, "127.0.0.1", PERSONAL["api_key"], HOSTED["SUBSCRIPTION_TRIAL_API_KEY"]):
            self.assertNotIn(secret.encode(), Path(path).read_bytes())

    def test_sliding_expiry_overrides_desktop_idle_timeout(self):
        app = self.app(PUBLIC_MAX_VISITORS=1)
        b = Browser(app)
        b.call()
        b.call(SAVE, PERSONAL)
        data = b.draft()
        b.grant(data)
        self.now += 65 * 60
        app.reap()
        self.assertEqual(app.capacity.used, 0)
        b.call("/api/conversations/" + data["id"])
        self.now += 65 * 60
        self.assertEqual(b.call()["cloud_model"]["mode"], "personal")
        Browser(app).call(expected=503)
        self.now += IDLE
        b.call("/api/conversations", expected=401)
        self.assertFalse(app.visitors)
        self.assertIsNone(b.call()["cloud_model"]["personal"])

    def test_public_search_and_images_are_bound_to_consent(self):
        b = Browser(self.app())
        b.call()
        data = {**b.draft(), "message": REQUEST, "auto_web": True,
                "attachments": [{"name": "page.png", "data": PROBE_IMAGE}]}
        p = b.call("/api/preview", data)
        self.assertTrue(p["scope"]["auto"] and p["search_recipient"])
        self.assertNotIn("revision_extension", p["budget"])
        self.assertFalse(p["scope"]["web"])
        self.assertIn("image", [doc["kind"] for doc in p["documents"]])
        b.call("/api/discard", {"id": data["id"], "preview_id": p["preview_id"]})
        self.assertEqual(b.app.capacity.used, 0)
        b.call(SAVE, PERSONAL)
        personal = b.call("/api/preview", {**data, "attachments": []})
        self.assertEqual(personal["budget"]["revision_extension"], 2)
        b.call("/api/discard", {"id": data["id"], "preview_id": personal["preview_id"]})
        b.call("/api/preview", data, 400)
        b.call("/api/preview", {**data, "attachments": [{"name": "huge.png", "data": "A"*11184816}]}, 413)
        self.client.assert_not_called()
        other = Browser(self.app(PUBLIC_WEB="false"))
        self.assertFalse(other.call()["allow_web"])
        p = other.call("/api/preview", {**other.draft(), "auto_web": True, "message": REQUEST})
        self.assertFalse(p["scope"]["web"])
        self.assertFalse(p["scope"].get("auto") or p["search_recipient"])

    def test_web_capacity_charges_only_new_utf8_sources_and_releases_on_delete(self):
        app = self.app()
        b = Browser(app)
        b.call()
        session = b.call("/api/new", {})
        for number in (1, 2):
            grant = b.grant({**ident(session), "message": REQUEST, "auto_web": True,
                             "history_selection": [1] if number == 2 else []})
            before = app.capacity.used
            pages = [{"kind": "web", "turn": number, "id": f"W{number}_{index}",
                      "label": "条款", "content": value}
                     for index, value in enumerate(("付费说明" * 15000, "💡 19 USD"), 1)]
            with patch("agent.v3.runtime.run_turn", return_value={"sources": pages}):
                session = b.finish(b.call("/api/start", grant))
            expected = before + sum(len(p["content"].encode()) for p in pages)
            self.assertEqual(app.capacity.used, expected)
        session = b.call("/api/task/select", {**ident(session), "title": "新任务"})
        self.assertEqual(app.capacity.used, expected)
        b.call("/api/delete", ident(session))
        self.assertEqual(app.capacity.used, 0)

    def test_web_capacity_rejection_and_failed_write_preserve_previous_turn(self):
        app = self.app()
        b = Browser(app)
        b.call()
        session = b.finish(b.call("/api/start", b.grant(b.draft())))
        original = app.capacity.used
        pages = [{"kind": "web", "turn": 2, "id": "W2_1", "label": "条款", "content": "价格"}]
        with patch("agent.v3.runtime.run_turn", return_value={"sources": pages}):
            for name, status in (("visitor", 413), ("site", 503), ("persistence", 503)):
                grant = b.grant({**ident(session), "message": REQUEST, "auto_web": True})
                limit = app.capacity.used + len("价格".encode()) - 1
                constraints = {"visitor": patch("public_trial.service.VISITOR_LIMIT", limit),
                               "site": patch.object(app.capacity, "limit", limit),
                               "persistence": patch("public_trial.service.Visitor._persist",
                                                    side_effect=HistoryError(503, "模拟写入失败"))}
                with self.subTest(name=name), constraints[name]:
                    state = b.wait_for(b.call("/api/start", grant), "error")
                    self.assertEqual(state["error_status"], status)
                    self.assertEqual(app.capacity.used, original)
                    self.assertEqual(b.call("/api/conversations/" + session["id"]), session)
        b.call("/api/cloud/clear", {})
        self.assertEqual(app.capacity.used, 0)

    def test_web_capacity_includes_other_pending_preview_during_commit(self):
        app = self.app()
        b = Browser(app)
        b.call()
        entered, release = Event(), Event()

        def delayed(**kwargs):
            entered.set()
            release.wait(3)
            return {"sources": [{"kind": "web", "turn": 1, "id": "W1_1",
                                 "label": "条款", "content": "价格"}]}

        with patch("agent.v3.runtime.run_turn", side_effect=delayed):
            initial = b.grant({**b.draft(), "auto_web": True})
            reserved = app.capacity.used
            job = b.call("/api/start", initial)
            try:
                self.assertTrue(entered.wait(2))
                pending = b.grant(b.draft())
                combined = app.capacity.used
                with patch("public_trial.service.VISITOR_LIMIT", combined):
                    release.set()
                    self.assertEqual(b.wait_for(job, "error")["error_status"], 413)
            finally:
                release.set()
        self.assertEqual(app.capacity.used, combined - reserved)
        b.call("/api/discard", {"id": pending["id"], "preview_id": pending["preview_id"]})
        self.assertEqual(app.capacity.used, 0)

    def test_both_protocols_run_research_and_review_with_selected_key(self):
        self.mock.stop()
        for mode in ("hosted", "personal"):
            with self.subTest(mode=mode):
                web = PublicWeb()
                app = self.app()
                app.transport = web
                b = Browser(app)
                config = b.call()
                calls = [tool("propose_search", service="B 站大会员", keywords="退款 取消"),
                         tool("read_webpage", link="L1")]
                replies = ["可以取消。〔W1_1〕", YES]
                if mode == "personal":
                    config = b.call(SAVE, PERSONAL)
                    wire = [completed({"type": "function_call", "call_id": f"call{i}",
                                       **call["tool_calls"][0]["function"]}) for i, call in enumerate(calls)]
                    wire.extend(completed({"type": "message", "content": [{"type": "output_text", "text": text}]})
                                for text in replies)
                else:
                    chat = Wire(calls + replies)

                    def wire(client, url, body, *, timeout):
                        return chat(url, body, timeout=timeout)

                with patch("model_api.ModelClient.request", autospec=True, side_effect=wire) as send:
                    grant = b.grant({**ident(b.call("/api/new", {})), "message": REQUEST + "，我的订单号是987654321",
                                     "auto_web": True})
                    self.assertFalse(web.queries or web.pages or send.called)
                    job = b.call("/api/start", grant)
                    approval = b.wait_for(job, "approval")["approval"]
                    self.assertEqual(approval["kind"], "research")
                    self.assertEqual(approval["value"], "B 站大会员 退款 取消")
                    self.assertEqual(send.call_count, 1)
                    decision = {"job_id": job["job_id"], "approval_id": approval["id"], "allow": True}
                    outsider = Browser(app)
                    outsider.call()
                    outsider.call("/api/approve", decision, 409)
                    self.assertFalse(web.queries or web.pages)
                    b.call("/api/approve", decision)
                    session = b.finish(job)
                self.assertEqual(web.queries, ["B 站大会员 退款 取消"])
                self.assertEqual(web.pages, [PAGE])
                result = session["turns"][0]["result"]
                self.assertEqual(result["review"]["decision"], "approve")
                self.assertEqual(result["citations"][0]["kind"], "web")
                self.assertEqual(send.call_count, 4)
                self.assertNotIn("tools", send.call_args_list[-1].args[2])
                for call in send.call_args_list:
                    client, url, body = call.args
                    self.assertEqual(client.key, PERSONAL["api_key"] if mode == "personal"
                                     else HOSTED["SUBSCRIPTION_TRIAL_API_KEY"])
                    self.assertEqual(url, config["recipient"])
                    self.assertLessEqual(body.get("max_tokens", body.get("max_output_tokens")), 6000)
                    self.assertNotIn(client.key, str(body))

    def test_declining_a_model_proposal_prevents_traffic_and_approval_replay(self):
        self.mock.stop()
        app = self.app()
        app.transport = PublicWeb()
        b = Browser(app)
        b.call()
        grant = b.grant({**ident(b.call("/api/new", {})), "message": NATURAL, "auto_web": True})
        wire = Wire([tool("propose_search", service="网易云音乐", keywords="会员 月费 年费"),
                     "未联网查询。请提供会员价格页以比较月费和年费。", YES])
        with patch("model_api.ModelClient.request", side_effect=wire):
            job = b.call("/api/start", grant)
            proposal = b.wait_for(job, "approval")["approval"]
            self.assertEqual(proposal["value"], "网易云音乐 会员 月费 年费")
            decision = {"job_id": job["job_id"], "approval_id": proposal["id"]}
            b.call("/api/approve", {**decision, "allow": False})
            b.call("/api/approve", {**decision, "allow": True}, 409)
            result = b.finish(job)["turns"][0]["result"]
        self.assertEqual(result["review"]["decision"], "approve")
        self.assertEqual(result["usage"]["web"], {"search": 0, "read": 0, "http": 0})
        self.assertEqual(packet(wire.calls[-1])["web_activity"]["denied"], ["approval_refused"])
        self.assertEqual(app.transport.queries + app.transport.pages, [])

    def test_only_personal_requires_setup_and_railway_ip_limit(self):
        app = self.app({}, RAILWAY_ENVIRONMENT_ID="cloud", PUBLIC_IP_DAILY=1)
        b = Browser(app)
        self.assertFalse(b.call()["has_key"])
        data = b.draft()
        b.call("/api/preview", data, 403)
        b.call(SAVE, PERSONAL)
        b.finish(b.call("/api/start", b.grant(data), HTTP_X_REAL_IP="192.0.2.1"))
        other = Browser(app)
        self.assertEqual(other.call(HTTP_X_REAL_IP="192.0.2.1",
                                    HTTP_X_FORWARDED_FOR="192.0.2.2")["quota"]["personal_left"], 0)
        self.assertEqual(other.call(HTTP_X_REAL_IP="192.0.2.2")["quota"]["personal_left"], 1)

    def test_concurrency_survives_clear_until_upstream_exits(self):
        app = self.app(PUBLIC_CONCURRENCY=1)
        a, b = Browser(app), Browser(app)
        a.call()
        b.call()
        entered, release = Event(), Event()

        class Delayed(DemoClient):
            def complete(self, *args, **kwargs):
                entered.set()
                release.wait(3)
                return super().complete(*args, **kwargs)

        self.client.side_effect = Delayed
        try:
            a.call("/api/start", a.grant(a.draft()))
            self.assertTrue(entered.wait(2))
            a.call(SAVE, PERSONAL, 409)
            a.call("/api/cloud/clear", {})
            b.call("/api/start", b.grant(b.draft()), 429)
            self.assertEqual(app.usage.report()["starts"], 1)
            self.assertEqual(b.call()["quota"]["hosted_left"], 5)
        finally:
            release.set()
        self.assertTrue(app.capacity.slots.acquire(timeout=3))
        app.capacity.slots.release()
        self.assertEqual(app.capacity.used, 0)
        b.finish(b.call("/api/start", b.grant(b.draft())))
        self.assertEqual(app.usage.report()["starts"], 2)
