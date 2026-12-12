"""Use the real request handlers with synthetic data and an isolated history."""

from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import app
from analysis_jobs import AnalysisJobs
from conversations import ConversationStore, HistoryError
from model_profiles import Connection
from sessions import Sessions
from test_agent import PNG, client_with, finding, turn, upload
from test_conversations import FIRST_CHAT, SECOND_CHAT, PROFILE
from test_model_calculation_flow import response


QUESTION = "按两个月算，不联网。"


def picture_client(shared_quote=False):
    first, renewal = "首月9元", "次月起每月20元"
    if shared_quote:
        first = renewal = "首月9元，次月起每月20元。"
    intake = turn(finding("first_price", "900", first, "F1"),
                  finding("renewal_price", "2000", renewal, "F1"),
                  finding("cycle", "按月", "连续包月", "F1"),
                  duration_intent="explicit", duration_quote="按两个月算", months=2, focus="cost", allow_web=False)
    plan = {"id": "C1", "label": "两个月支出", "purpose": "订阅支出", "unit": "CNY",
            "expression": "initial + monthly", "assumptions": [], "inputs": [
                {"name": "initial", "unit": "CNY", "value": "9", "quote": "首月9元", "source_id": "R1"},
                {"name": "monthly", "unit": "CNY", "value": "20", "quote": "次月起每月20元",
                 "source_id": "R1" if shared_quote else "R2"}]}
    return client_with(intake, response(calculations=[plan]), response([
        {"text": "首月识别为9元，续费20元，需先核对截图。", "citations": ["R1"] if shared_quote else ["R1", "R2"]}]))


class ReviewAndDeletionTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        history = ConversationStore(Path(directory.name) / "history.sqlite3")
        history.initialize()
        profiles = Mock()
        profiles.resolve.return_value = Connection(replace(PROFILE, images=True), "")
        profiles.listing.return_value = {"web_model_id": None}
        mocks = patch.multiple(app, HISTORY=history, SESSIONS=Sessions(history), JOBS=AnalysisJobs(),
                               PROFILES=profiles, connect=Mock())
        mocks.start()
        self.addCleanup(mocks.stop)

    def start(self, client, identifier=FIRST_CHAT):
        app.connect.return_value = client
        preview = app.preview_request({"conversation_id": identifier, "revision": 0, "after_turn": 0,
                                       "message": QUESTION, "attachments": [upload("synth.png", PNG)]})
        return app.start_chat({"preview_id": preview["preview_id"], "consent": True})["job_id"]

    def completed(self, token):
        for _ in range(200):
            job = app.JOBS.read(token)
            if job["status"] == "complete":
                return job["result"]
            self.assertEqual(job["status"], "running")
            time.sleep(.005)
        self.fail("Model fixture did not finish")

    def review_in_sequence(self, shared_quote):
        client = picture_client(shared_quote)
        sent = self.completed(self.start(client))
        self.assertEqual(sent["answer"]["calculations"][0]["status"], "needs_confirmation")
        ids = {item["field"]: item["evidence_id"] for item in sent["answer"]["reviews"]}
        self.assertIn("cycle", ids)
        for field, remaining in [("first_price", [ids["renewal_price"]]), ("renewal_price", [])]:
            sent = app.confirm_request({"conversation_id": FIRST_CHAT, "turn": 1, "revision": sent["revision"],
                                        "confirmed": True, "decisions": [{"evidence_id": ids[field], "action": "confirm"}]})
            app.SESSIONS = Sessions(app.HISTORY)
            restored = app.SESSIONS.read(FIRST_CHAT)["turns"][0]["answer"]
            self.assertEqual(restored["recalculation"]["review_ids"], remaining)
            self.assertNotIn("calculations", restored)
            self.assertEqual(restored["reply"]["status"], "outdated")
        self.assertEqual([item["field"] for item in restored["reviews"]], ["cycle"])
        preview = app.preview_request({"conversation_id": FIRST_CHAT, "after_turn": 1, "revision": sent["revision"],
                                       "message": QUESTION})
        self.assertTrue(all(item["type"] == "input_text" for item in preview["content"]))
        self.assertEqual(client.create.call_count, 3)
        self.assertEqual(len(app.SESSIONS.read(FIRST_CHAT)["turns"]), 1)

    def test_partial_review_survives_restart_and_does_not_resend_attachment(self):
        self.review_in_sequence(False)

    def test_two_fields_sharing_one_image_quote_remain_independent(self):
        self.review_in_sequence(True)

    def test_delete_revokes_cached_job_only_after_revision_check(self):
        first = self.start(picture_client())
        result = self.completed(first)
        other = self.start(picture_client(), SECOND_CHAT)
        self.completed(other)
        delete = app.POST_HANDLERS["/api/conversations/delete"]
        with self.assertRaises(HistoryError):
            delete({"conversation_id": FIRST_CHAT, "revision": 0})
        self.assertEqual(app.JOBS.read(first)["result"]["message"], QUESTION)
        delete({"conversation_id": FIRST_CHAT, "revision": result["revision"]})
        for lookup in (app.JOBS.read, app.JOBS.cancel):
            with self.assertRaises(HistoryError) as error:
                lookup(first)
            self.assertEqual(error.exception.status, 404)
        self.assertEqual(app.JOBS.read(other)["status"], "complete")
        self.assertEqual([row["id"] for row in app.HISTORY.list()], [SECOND_CHAT])

    def test_delete_revokes_inflight_token_before_worker_returns_and_prevents_late_commit(self):
        entered, release = threading.Event(), threading.Event()
        client = picture_client()
        original = client.create

        def delayed(**options):
            entered.set()
            release.wait(2)
            return original(**options)

        app.JOBS = AnalysisJobs(max_active=1)
        client.create = delayed
        token = self.start(client)
        try:
            self.assertTrue(entered.wait(1))
            app.delete_conversation({"conversation_id": FIRST_CHAT, "revision": 0})
            with self.assertRaises(HistoryError) as error:
                app.JOBS.read(token)
            self.assertEqual(error.exception.status, 404)
            with self.assertRaises(HistoryError) as error:
                app.JOBS.submit(lambda _: {})
            self.assertEqual(error.exception.status, 429)
        finally:
            release.set()
        for _ in range(200):
            if token not in app.JOBS.jobs:
                break
            time.sleep(.005)
        self.assertNotIn(token, app.JOBS.jobs)
        self.assertEqual(original.call_count, 1)
        self.assertEqual(app.HISTORY.list(), [])


if __name__ == "__main__":
    unittest.main()
