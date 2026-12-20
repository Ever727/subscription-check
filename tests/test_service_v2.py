"""V2 consent and storage boundaries. All data and model responses are synthetic."""

import base64
from copy import deepcopy
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from agent.demo import reply
from app import LocalServer
from conversations import ConversationStore, HistoryError
from previews import PREVIEW_TTL
from storage.service import Service, SESSION_TTL


MATERIALS = Path(__file__).resolve().parents[1] / "docs" / "acceptance"
TEST_KEY = "synthetic-credential"
SOURCE = {"label": "Test", "url": "https://example.org/help", "kind": "web",
          "content": "example terms", "truncated": False, "retrieved_at": "test"}
RESULT = {"status": "complete", "answer": "synthetic reply", "claims": [], "gaps": [],
          "state": {"sources": [SOURCE]}, "usage": {}, "diagnostics": []}


def attachment(path, **fields):
    encoded = base64.b64encode((MATERIALS / path).read_bytes()).decode("ascii")
    return {"name": "ORIGINAL-NAME" + Path(path).suffix, "data": encoded, **fields}


def start_data(preview, **extra):
    return {**{k: preview[k] for k in ("id", "revision", "preview_id")}, "consent": True, **extra}


def session_data(session):
    return {k: session[k] for k in ("id", "revision")}


def new_preview(service, session, **fields):
    return service.preview({**session_data(session), "message": "question", **fields})


def wait_for(jobs, token, expected="complete"):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        job = jobs.read(token)
        if job["status"] == expected:
            return job
        if job["status"] in ("error", "cancelled", "complete"):
            raise AssertionError(job["status"])
        time.sleep(0.005)
    raise AssertionError("job timed out")


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.now = 0
        self.runner = Mock(return_value=RESULT)
        self.service = Service(self.root, key=TEST_KEY, clock=lambda: self.now, runner=self.runner)
        self.db = self.service.history.path
        self.session = self.service.new()

    def submit(self, preview):
        token = self.service.start(start_data(preview))["job_id"]
        self.session = wait_for(self.service.jobs, token)["result"]
        return token

    def test_preview_and_history_match_runtime_and_sqlite(self):
        png = attachment("images/01-active.png", page=9)
        docx = attachment("scenarios/fixtures/subscription-plan.docx")
        preview = new_preview(self.service, self.session, attachments=[png, docx])
        self.assertNotIn("ORIGINAL-NAME", str(preview))
        self.assertNotIn(docx["data"], str(preview))
        self.assertEqual(preview["materials"][0]["page"], 9)
        self.assertIn("示例视频", preview["materials"][1]["content"])
        self.assertFalse(self.runner.called)
        self.submit(preview)
        for key in ("message", "history", "materials", "scope", "mode"):
            self.assertEqual(self.runner.call_args.kwargs[key], preview[key])
        self.assertFalse(self.db.exists())
        self.assertEqual(self.service.list()["conversations"], [])
        saved = self.service.save(session_data(self.session))
        self.assertTrue(saved["saved"])
        self.assertEqual(self.service.history.attachment(saved["id"], 1, 1)[2], base64.b64decode(png["data"]))
        self.assertEqual(self.service.history.attachment(saved["id"], 1, 2)[2],
                         preview["materials"][1]["content"].encode())
        reopened = Service(self.root, runner=self.runner)
        self.assertEqual(reopened.read(saved["id"]), saved)
        self.assertEqual(new_preview(reopened, saved)["history"], [])
        next_preview = new_preview(reopened, saved, include_history=True)
        row, = next_preview["history"]
        self.assertEqual(row["materials"], preview["materials"])
        self.assertEqual(row["sources"], [SOURCE])
        self.assertNotIn("synthetic reply", str(row))
        token = reopened.start(start_data(next_preview))["job_id"]
        updated = wait_for(reopened.jobs, token)["result"]
        self.assertEqual(len(updated["turns"]), 2)
        self.assertEqual(Service(self.root).read(saved["id"]), updated)
        self.assertEqual(self.runner.call_args.kwargs["history"], next_preview["history"])

    def test_approved_page_is_identical_at_both_mocked_provider_calls(self):
        self.service.runner = None
        question = "请核对这页的续费状态"
        claim = {"text": "页面显示已关闭。", "refs": [{"id": "E2", "quote": "已关闭", "region": "右下角"}]}
        draft = reply(tool="submit_answer", args={"claims": [claim], "gaps": []})
        draft["choices"][0]["message"]["reasoning_content"] = "private-reasoning"
        review = reply({"verdicts": [{"id": "C1", "verdict": "SUPPORTED"}], "missing": [], "retry": False})
        sent = []
        responses = iter((draft, review))

        def capture(url, body, **kwargs):
            # Tool continuations append to the transcript after returning.
            sent.append((url, deepcopy(body)))
            return next(responses)

        with patch("providers.deepseek.DeepSeek.request", side_effect=capture) as send, \
                patch("web_tools._request", side_effect=AssertionError):
            p = new_preview(self.service, self.session, message=question, demo=False,
                            attachments=[attachment("images/02-closed.png", page=7)])
            send.assert_not_called()
            self.submit(p)
        self.assertEqual(send.call_count, 2)
        for url, body in sent:
            self.assertEqual(url, p["recipient"])
            self.assertEqual(body["model"], p["model"])
            self.assertNotIn(TEST_KEY, str(body))
            self.assertNotIn("ORIGINAL-NAME", str(body))
            self.assertNotIn("private-reasoning", str(body))
            content = body["messages"][1]["content"]
            self.assertEqual([x["image_url"]["url"] for x in content if x["type"] == "image_url"],
                             [p["materials"][0]["content"]])
        stored = self.service.save(session_data(self.session))
        self.assertNotIn("private-reasoning", str(stored))
        self.assertNotIn(TEST_KEY, str(stored))
        self.assertEqual(stored["turns"][0]["result"]["claims"][0]["evidence"][0]["page"], 7)

    def test_no_web_scope_removes_unapproved_terms_and_rejects_secrets(self):
        p = new_preview(self.service, self.session, demo=False,
                        scope={"web": False, "topics": ["unused"], "domains": ["example.org"]})
        self.assertEqual(p["scope"]["topics"], [])
        self.assertEqual(p["scope"]["domains"], [])
        self.assertEqual(p["search_recipient"], "")
        for values in ({"service": "name@example.org"}, {"topics": ["123456789"]},
                       {"domains": ["example.org/private"]}, {"domains": ["127.0.0.1"]}):
            with self.assertRaises(ValueError):
                new_preview(self.service, self.session, demo=False, scope={"web": True, **values})
        self.runner.assert_not_called()

    def test_only_flattened_images_and_page_numbers(self):
        image = attachment("images/01-active.png")
        bad = base64.b64encode(base64.b64decode(image["data"]) + b"original").decode()
        for file in (attachment("scenarios/fixtures/subscription-plan.pdf"),
                     {**image, "data": bad}, {**image, "page": True}, {**image, "page": 0},
                     {**image, "name": "raw.jpg"}, attachment("scenarios/fixtures/subscription-plan.docx", page=1)):
            with self.assertRaises(ValueError):
                new_preview(self.service, self.session, attachments=[file])
        self.runner.assert_not_called()

    def test_preview_mutation_cannot_change_approved_content(self):
        p = new_preview(self.service, self.session)
        p["message"] = "substitution"
        p["scope"]["web"] = True
        self.submit(p)
        self.assertEqual(self.runner.call_args.kwargs["message"], "question")
        self.assertFalse(self.runner.call_args.kwargs["scope"]["web"])
        with self.assertRaises(HistoryError):
            self.service.start(start_data(p))

    def test_changed_input_profile_and_expiry_revoke_grants(self):
        def draft():
            return new_preview(self.service, self.session, demo=False)
        stale = draft()
        new_preview(self.service, self.session, message="new")
        with self.assertRaises(HistoryError):
            self.service.start(start_data(stale))
        stale = draft()
        self.service.set_key("another-test-credential")
        with self.assertRaises(HistoryError):
            self.service.start(start_data(stale))
        stale = draft()
        self.now += PREVIEW_TTL
        with self.assertRaises(HistoryError):
            self.service.start(start_data(stale))
        with self.assertRaises(ValueError):
            self.service.start(start_data(draft(), consent=False))
        with self.assertRaises(ValueError):
            self.service.start(start_data(draft(), message="different"))
        self.runner.assert_not_called()

    def test_save_increments_revision_and_rejects_stale_start_and_delete(self):
        self.submit(new_preview(self.service, self.session))
        p = new_preview(self.service, self.session)
        current = self.service.save(session_data(self.session))
        with self.assertRaises(HistoryError):
            self.service.start(start_data(p))
        with self.assertRaises(HistoryError):
            self.service.end(session_data(self.session), delete=True)
        self.assertEqual(self.service.read(current["id"]), current)

    def test_history_isolated_on_scope_switch_or_crossing_demo_to_live(self):
        self.submit(new_preview(self.service, self.session, scope={"service": "Old", "region": "US"}))
        self.submit(new_preview(self.service, self.session, include_history=True))
        for args in ({"scope": {"region": "HK"}}, {"mode": "switch"}, {"demo": False}):
            draft = new_preview(self.service, self.session, include_history=True, **args)
            self.assertEqual((draft["mode"], draft["history"]), ("switch", []))
        self.submit(new_preview(self.service, self.session, message="fresh", scope={"service": "New"}))
        history = new_preview(self.service, self.session, include_history=True)["history"]
        self.assertEqual([t["message"] for t in history], ["fresh"])

    def test_correction_and_same_subscription_gate(self):
        for mode in ("correction", "after"):
            with self.assertRaises(ValueError):
                new_preview(self.service, self.session, mode=mode)
        self.submit(new_preview(self.service, self.session, mode="after", same_subscription=True))
        preview = new_preview(self.service, self.session, mode="correction", include_history=True,
                              correction={"old": "旧期限", "new": "新期限", "basis": "原始页面"})
        self.assertIn("新期限", preview["message"])
        self.assertIn("旧期限", preview["message"])
        self.assertIn("原始页面", preview["message"])
        self.assertEqual(preview["history"][0]["mode"], "after")
        self.submit(preview)
        self.assertEqual(self.runner.call_args.kwargs["message"], preview["message"])

    def test_temp_limit_expiry_and_cache_erasure(self):
        token = self.submit(new_preview(self.service, self.session, message="1234"))
        with patch("storage.service.MAX_SESSION_BYTES", 5):
            with self.assertRaises(HistoryError) as failure:
                new_preview(self.service, self.session, message="56")
            self.assertEqual(failure.exception.status, 413)
        draft = new_preview(self.service, self.session, message="ok")
        self.now += SESSION_TTL
        self.service.reap()
        self.assertNotIn(draft["id"], self.service.previews.pending)
        with self.assertRaises(HistoryError):
            self.service.read(self.session["id"])
        with self.assertRaises(HistoryError):
            self.service.jobs.read(token)
        self.assertFalse(self.db.exists())

    def test_web_sources_count_towards_temporary_limit(self):
        with patch("storage.service.MAX_SESSION_BYTES", 5):
            preview = new_preview(self.service, self.session, message="one")
            token = self.service.start(start_data(preview))["job_id"]
            self.assertEqual(wait_for(self.service.jobs, token, "error")["error_status"], 413)
        self.assertFalse(self.db.exists())
        self.assertEqual(self.service.read(self.session["id"]), self.session)

    def test_key_change_cancels_late_commit_without_touching_saved_turn(self):
        self.submit(new_preview(self.service, self.session, demo=False))
        saved = self.service.save(session_data(self.session))
        arrived, resume = threading.Event(), threading.Event()

        def pending(**kwargs):
            arrived.set()
            resume.wait(2)
            return RESULT

        self.runner.side_effect = pending
        p = new_preview(self.service, saved, demo=False)
        token = self.service.start(start_data(p))["job_id"]
        self.assertTrue(arrived.wait(1))
        self.service.set_key("")
        resume.set()
        wait_for(self.service.jobs, token, "cancelled")
        self.assertEqual(Service(self.root).read(saved["id"]), saved)

    def test_expiring_temp_session_removes_pending_approval(self):
        def pending(**kw):
            kw["approve"]({"kind": "query", "value": "example", "reason": "sample"})
            return RESULT

        self.runner.side_effect = pending
        p = new_preview(self.service, self.session, scope={"web": True})
        token = self.service.start(start_data(p))["job_id"]
        request = wait_for(self.service.jobs, token, "approval")["approval"]
        self.now += SESSION_TTL
        self.service.reap()
        with self.assertRaises(HistoryError):
            self.service.jobs.decide(token, request["id"], True)
        with self.assertRaises(HistoryError):
            self.service.jobs.read(token)
        with self.assertRaises(HistoryError):
            self.service.read(self.session["id"])
        self.assertFalse(self.db.exists())

    def test_delete_purges_saved_files_results_and_inflight_write(self):
        prior = self.submit(new_preview(self.service, self.session, attachments=[attachment("images/01-active.png")]))
        saved = self.service.save(session_data(self.session))
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()

        def slow(**kw):
            entered.set()
            release.wait(2)
            try:
                kw["guard"]()
            finally:
                finished.set()
            return RESULT

        self.runner.side_effect = slow
        p = new_preview(self.service, saved, include_history=True)
        active = self.service.start(start_data(p))["job_id"]
        self.assertTrue(entered.wait(1))
        self.service.end(session_data(saved), delete=True)
        release.set()
        self.assertTrue(finished.wait(1))
        for token in (prior, active):
            with self.assertRaises(HistoryError):
                self.service.jobs.read(token)
        self.assertEqual(self.service.list()["conversations"], [])
        with self.assertRaises(HistoryError):
            self.service.read(saved["id"])
        with self.service.history.connection() as db:
            for table in ("conversations", "turns", "attachments"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_scope_decision_bound_to_job_and_pending_request(self):
        observed = []
        def work(**kw):
            for term in ("A", "B"):
                observed.append(kw["approve"]({"kind": "query", "value": term, "reason": "test"}))
            return RESULT

        self.runner.side_effect = work
        p = new_preview(self.service, self.session, scope={"web": True, "topics": ["one"]})
        jobs = self.service.jobs
        token = self.service.start(start_data(p))["job_id"]
        ask = wait_for(jobs, token, "approval")["approval"]
        self.assertEqual(ask["value"], "A")
        jobs.decide(token, ask["id"], False)
        again = wait_for(jobs, token, "approval")["approval"]
        with self.assertRaises(HistoryError):
            jobs.decide(token, ask["id"], True)
        jobs.decide(token, again["id"], True)
        wait_for(jobs, token)
        self.assertEqual(observed, [False, True])

    def test_cancel_approval_and_no_web_never_authorizes_extra_scope(self):
        def work(**kw):
            self.assertFalse(kw["approve"]({"kind": "domain", "value": "example.org", "reason": "test"}))
            return RESULT

        self.runner.side_effect = work
        p = new_preview(self.service, self.session, scope={"web": True})
        jobs = self.service.jobs
        token = self.service.start(start_data(p))["job_id"]
        wait_for(jobs, token, "approval")
        jobs.cancel(token)
        wait_for(jobs, token, "cancelled")
        self.assertEqual(self.service.read(self.session["id"])["turns"], [])
        self.submit(new_preview(self.service, self.session, scope={"web": False}))

    def test_old_history_read_only_and_deletable(self):
        store = ConversationStore(self.db)
        store.initialize()
        old = {"revision": 1, "context": {}, "turns": [
            {"number": 1, "message": "legacy", "model_label": "old",
             "answer": {"reply": {"paragraphs": [{"text": "visible"}]}}, "files": []}]}
        store.write_snapshot("a" * 32, old)
        session = self.service.read("a" * 32)
        self.assertTrue(session["legacy"])
        self.assertEqual(session["turns"][0]["result"]["answer"], "visible")
        with self.assertRaises(HistoryError):
            new_preview(self.service, session)
        self.service.end(session_data(session), delete=True)
        self.assertEqual(self.service.list()["conversations"], [])


class LocalHTTPTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.service = Service(Path(directory.name), demo_only=True)
        self.server = LocalServer(self.service, port=0)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 1)
        self.addCleanup(self.server.shutdown)

    def call(self, path, data=None, status=200, headers=None):
        conn = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            conn.request("GET" if data is None else "POST", path,
                         body=None if data is None else json.dumps(data),
                         headers={"Content-Type": "application/json", **(headers or {})})
            response = conn.getresponse()
            self.assertEqual(response.status, status)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            raw = response.read()
            return json.loads(raw) if "application/json" in response.getheader("Content-Type") else raw
        finally:
            conn.close()

    def test_demo_roundtrip_through_the_only_execution_path(self):
        with patch("web_tools._request", side_effect=AssertionError), \
                patch("providers.deepseek.DeepSeek.complete", side_effect=AssertionError):
            self.assertTrue(self.call("/api/config")["demo_only"])
            self.call("/api/key", {"key": TEST_KEY}, 403)
            session = self.call("/api/new", {})
            data = {**session_data(session), "message": "demo", "demo": False}
            self.call("/api/preview", data, 403)
            data["demo"] = True
            self.call("/api/chat", data, 404)
            self.call("/api/start", data, 400)
            p = self.call("/api/preview", data)
            token = self.call("/api/start", start_data(p))["job_id"]
            result = wait_for(self.service.jobs, token)["result"]
            self.assertEqual(self.call("/api/jobs/" + token)["result"], result)
            self.assertTrue(result["turns"][0]["result"]["demo"])
            self.assertTrue(all(result["turns"][0]["result"]["checks"].values()))
            self.assertEqual(self.call("/api/conversations")["conversations"], [])
            saved = self.call("/api/save", session_data(result))
            self.assertEqual(self.call("/api/conversations/" + saved["id"]), saved)
            self.call("/api/delete", session_data(saved))
            self.call("/api/jobs/" + token, status=404)

    def test_restrict_host_origin_media_and_files(self):
        self.assertIn(b"html", self.call("/"))
        self.call("/api/config", headers={"Host": "external.example"}, status=403)
        self.call("/api/new", {}, headers={"Origin": "https://outside.example"}, status=403)
        self.call("/api/new", {}, headers={"Content-Type": "text/plain"}, status=415)
        for path in ("/../app.py", "/vendor/pdfjs/legacy/build/pdf.mjs.map",
                     "/vendor/pdfjs/wasm/../../app.py", "/%2e%2e/hidden.js"):
            self.call(path, status=404)
