"""Real loopback HTTP tests with a fake provider and an isolated database."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from copy import deepcopy

import app
from conversations import ConversationStore
from sessions import Sessions
from model_profiles import ProfileStore
from mock_app import MockClient
from analysis_jobs import AnalysisJobs
from test_agent import PNG, upload, client_with
from test_model_calculation_flow import QUESTION, intake, calculation, response


class HttpModelClient(MockClient):
    """Adapt ordinary fixed replies to the model-led, no-calculation contract."""

    def create(self, **options):
        if options.get("text", {}).get("format", {}).get("name") == "subscription_agent_reply":
            options = deepcopy(options)
            options["text"]["format"]["name"] = "subscription_reply"
            result = super().create(**options)
            item = result["output"][0]["content"][0]
            payload = json.loads(item["text"])
            payload["calculations"] = []
            item["text"] = json.dumps(payload)
            return result
        return super().create(**options)


class HttpTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="subscription-http-")
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        history = ConversationStore(root / "history.sqlite3")
        history.initialize()
        profiles = ProfileStore(root / "models.json")
        profiles.save({"model": "fake", "base_url": "http://127.0.0.1:1/mock", "auth": "none", "protocol": "chat", "images": True})
        self.client = HttpModelClient()
        for target, value in (("app.HISTORY", history), ("app.SESSIONS", Sessions(history)), ("app.PROFILES", profiles), ("app.JOBS", AnalysisJobs())):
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
        self.assertEqual(sent["answer"]["reply"]["status"], "complete")
        self.assertIn("固定模拟", sent["answer"]["reply"]["paragraphs"][0]["text"])
        self.assertEqual([row["id"] for row in self.request("/api/conversations")[1]["conversations"]], [identifier])
        status, saved = self.request("/api/conversations/save", {"conversation_id": identifier, "revision": sent["revision"], "confirmed": True})
        self.assertEqual(status, 200)
        self.assertTrue(self.request("/api/conversations/" + identifier)[1]["saved"])
        self.assertEqual(self.request("/api/conversations/delete", {"conversation_id": identifier, "revision": saved["revision"]})[0], 200)
        self.assertEqual(self.request("/api/conversations/" + identifier)[0], 410)
        self.assertEqual(self.request("/api/conversations")[1]["conversations"], [])

    def test_model_cost_plan_preview_calculation_writer_and_database(self):
        from test_agent import finding, turn
        terms = "前3个月每月9元，之后每月25元。无最低订阅期限。"
        proposed = {"id": "C1", "label": "六个月使用费用", "purpose": "指定期间支出", "unit": "CNY",
                    "expression": "early * promo + regular * (months - promo)", "assumptions": [], "inputs": [
                        {"name": name, "value": value, "unit": unit, "source_id": source, "quote": quote}
                        for name, value, unit, source, quote in (
                            ("early", "9", "CNY", "R1", "前3个月每月9元"),
                            ("regular", "25", "CNY", "R1", "之后每月25元"),
                            ("promo", "3", "month", "R1", "前3个月"),
                            ("months", "6", "month", "user", "按6个月算"))]}
        client = client_with(turn(observations=[finding("pricing_terms", terms, terms)], months=6,
                                  duration_intent="explicit", duration_quote="按6个月算", focus="cost", allow_web=False),
                             response(calculations=[proposed]),
                             response([{"text": "6个月按所列条件合计102元。", "citations": ["C1", "R1"]}]))
        self.connect.return_value = client
        identifier = "f" * 32
        status, preview = self.request("/api/preview", {"conversation_id": identifier, "after_turn": 0, "revision": 0,
                                                       "message": "按6个月算。" + terms})
        self.assertEqual(status, 200)
        client.create.assert_not_called()
        status, sent = self.request("/api/chat", {"preview_id": preview["preview_id"], "consent": True})
        self.assertEqual(status, 200)
        self.assertEqual(client.create.call_count, 3)
        self.assertEqual(client.create.call_args_list[0].kwargs["input"][0]["content"], preview["content"])
        self.assertIsNone(sent["answer"]["estimate"])
        self.assertEqual(sent["answer"]["cost_engine"], "model_tools")
        self.assertEqual(sent["answer"]["calculations"][0]["result"], "102.00")
        self.assertEqual(sent["answer"]["reply"]["status"], "complete")
        tool_reply = json.loads(client.create.call_args.kwargs["input"][0]["content"][0]["text"])
        self.assertEqual(tool_reply["tool_results"][0]["result"], "102.00")
        app.SESSIONS.sessions.pop(identifier, None)  # Restore this turn from the isolated database.
        status, saved = self.request("/api/conversations/" + identifier)
        self.assertEqual(status, 200)
        self.assertEqual(saved["turns"][0]["answer"]["calculations"], sent["answer"]["calculations"])
        self.assertEqual(saved["turns"][0]["answer"]["reply"], sent["answer"]["reply"])
        status, followup = self.request("/api/preview", {"conversation_id": identifier, "after_turn": 1,
                                      "revision": sent["revision"], "message": "改按4个月算。"})
        self.assertEqual(status, 200)
        self.assertIn(terms, json.dumps(followup, ensure_ascii=False))
        self.assertIn("按6个月算", followup["summary"]["此前明确的计算条件"])
        self.assertEqual(client.create.call_count, 3)

    def test_review_invalidates_written_answer_without_another_model_request(self):
        identifier = "d" * 32
        status, preview = self.request("/api/preview", {"conversation_id": identifier, "after_turn": 0, "revision": 0,
                                      "message": "核对截图中的状态。", "attachments": [upload("test.png", PNG)]})
        self.assertEqual(status, 200)
        status, sent = self.request("/api/chat", {"preview_id": preview["preview_id"], "consent": True})
        self.assertEqual(sent["answer"]["reply"]["status"], "complete")
        evidence_id = sent["answer"]["reviews"][0]["evidence_id"]
        calls = self.connect.call_count
        status, updated = self.request("/api/confirm", {"conversation_id": identifier, "revision": sent["revision"],
                                      "turn": 1, "confirmed": True, "decisions": [{"evidence_id": evidence_id, "action": "confirm"}]})
        self.assertEqual(status, 200)
        self.assertEqual(updated["answer"]["reply"]["status"], "outdated")
        self.assertEqual(self.connect.call_count, calls)
        self.assertTrue(updated["answer"]["reply"]["sources"])

    def test_http_model_tool_plan_executes_and_restores_its_result(self):
        identifier = "f" * 32
        client = client_with(intake(), response(calculations=[calculation()]),
                             response([{"text": "按给定价格，使用半年共124元。", "citations": ["C1", "R1"]}]))
        self.connect.return_value = client
        status, preview = self.request("/api/preview", {"conversation_id": identifier, "after_turn": 0,
                                                        "revision": 0, "message": QUESTION})
        self.assertEqual(status, 200)
        client.create.assert_not_called()
        status, sent = self.request("/api/chat", {"preview_id": preview["preview_id"], "consent": True})
        self.assertEqual(status, 200)
        self.assertTrue(sent["saved"])
        self.assertEqual(client.create.call_count, 3)
        self.assertEqual(client.create.call_args_list[0].kwargs["input"][0]["content"], preview["content"])
        self.assertIsNone(sent["answer"]["estimate"])
        self.assertEqual(sent["answer"]["calculations"][0]["result"], "124.00")
        self.assertEqual(sent["answer"]["reply"]["status"], "complete")
        final_input = json.loads(client.create.call_args.kwargs["input"][0]["content"][0]["text"])
        self.assertEqual(final_input["tool_results"][0]["result"], "124.00")
        status, restored = self.request("/api/conversations/" + identifier)
        self.assertEqual(status, 200)
        self.assertEqual(restored["turns"][0]["answer"]["calculations"], sent["answer"]["calculations"])
        self.assertEqual(restored["turns"][0]["answer"]["reply"], sent["answer"]["reply"])
        self.assertEqual(client.create.call_count, 3)
        self.assertEqual(self.request("/api/conversations/delete", {"conversation_id": identifier,
                                                                    "revision": restored["revision"]})[0], 200)
        self.assertEqual(self.request("/api/conversations/" + identifier)[0], 410)

    def test_thirty_wrong_content_types_return_415_not_connection_reset(self):
        for _ in range(30):
            status, _ = self.request("/api/preview", {"message": "a" * 300}, {"Content-Type": "text/plain"})
            self.assertEqual(status, 415)
        self.connect.assert_not_called()

    def test_cross_origin_and_unpreviewed_requests_never_call_provider(self):
        self.assertEqual(self.request("/api/preview", {"message": "sample"}, {"Content-Type": "application/json", "Origin": "https://example.invalid"})[0], 403)
        self.assertEqual(self.request("/api/chat", {"message": "sample", "consent": True})[0], 409)
        self.connect.assert_not_called()

    def test_async_preview_progress_and_history(self):
        identifier = "d" * 32
        _, preview = self.request("/api/preview", {"conversation_id": identifier, "after_turn": 0, "revision": 0, "message": "首月 1 元。"})
        status, started = self.request("/api/chat/start", {"preview_id": preview["preview_id"], "consent": True})
        self.assertEqual(status, 200)
        path = "/api/jobs/" + started["job_id"]
        self.assertEqual(self.request(path, headers={"Origin": "https://example.invalid"})[0], 403)
        for _ in range(100):
            _, progress = self.request(path)
            if progress["status"] == "complete":
                break
            time.sleep(.01)
        self.assertEqual(progress["status"], "complete")
        self.assertTrue(progress["result"]["saved"])
        answer = self.request("/api/conversations/" + identifier)[1]["turns"][0]["answer"]
        self.assertIn("direct_answer", answer)
        self.assertEqual([event["stage"] for event in answer["analysis_process"]],
                         ["queued", "understanding", "checking_materials", "composing", "writing_answer"])
        self.assertEqual(answer["analysis_process"], progress["events"])
        self.assertEqual(self.request("/api/chat/start", {"preview_id": preview["preview_id"], "consent": True})[0], 409)

    def test_cancel_in_flight_does_not_save_and_allows_fresh_preview(self):
        identifier = "e" * 32
        entered, release = threading.Event(), threading.Event()
        original = self.client.create
        def delayed(**options):
            entered.set()
            release.wait(2)
            return original(**options)
        self.client.create = delayed
        payload = {"conversation_id": identifier, "after_turn": 0, "revision": 0, "message": "首月 1 元。"}
        _, preview = self.request("/api/preview", payload)
        _, started = self.request("/api/chat/start", {"preview_id": preview["preview_id"], "consent": True})
        try:
            self.assertTrue(entered.wait(1))
            self.assertEqual(self.request("/api/jobs/cancel", started)[1]["status"], "cancelling")
        finally:
            release.set()
        for _ in range(100):
            _, progress = self.request("/api/jobs/" + started["job_id"])
            if progress["status"] not in ("running", "cancelling"):
                break
            time.sleep(.01)
        self.assertEqual(progress["status"], "cancelled")
        self.assertEqual(self.request("/api/conversations")[1]["conversations"], [])
        self.assertEqual(self.request("/api/preview", payload)[0], 200)
