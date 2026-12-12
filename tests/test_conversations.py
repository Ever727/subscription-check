import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from dataclasses import replace

import app
from conversations import ConversationStore, HistoryError
from model_profiles import Profile, Connection
from sessions import Sessions, SESSION_TTL, PREVIEW_TTL
from model_api import ModelError, connect as connect_model
from chat_agent import analyze_chat
from test_agent import COMPLETE_TERMS, OFFER, PNG, TERMS, client_with, extracted, finding, turn, upload
from test_chat import cited_excerpt
from answer_writer import compose_answer

FIRST_CHAT = "a" * 32
SECOND_CHAT = "b" * 32
PROFILE = Profile("test", "模拟模型", "https://example.invalid", "fake-model", auth="none")


class ConversationTest(unittest.TestCase):
    def setUp(self):
        # These tests isolate history/preview semantics. The full writer path
        # is exercised by test_http and test_answer_writer.
        writer = patch("app.compose_answer", return_value=None)
        writer.start()
        self.addCleanup(writer.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = ConversationStore(Path(directory.name) / "history.sqlite3")
        self.store.initialize()
        self.now = 0
        self.sessions = Sessions(self.store, clock=lambda: self.now)
        for target, value in (("app.HISTORY", self.store), ("app.SESSIONS", self.sessions)):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("app.PROFILES.resolve", return_value=Connection(PROFILE, ""))
        patcher.start()
        self.addCleanup(patcher.stop)

    def preview(self, identifier=FIRST_CHAT, **data):
        try:
            state = self.sessions.read(identifier)
            revision, after = state["revision"], len(state["turns"])
        except HistoryError:
            revision, after = 0, 0
        return app.preview_request({"conversation_id": identifier, "revision": revision, "after_turn": after,
                                    "model_id": PROFILE.id, "message": OFFER + TERMS, **data})

    def send(self, response=None, identifier=FIRST_CHAT, writer_responses=(), **data):
        preview = self.preview(identifier, **data)
        client = client_with(response or turn(*COMPLETE_TERMS), *writer_responses)
        with patch("app.connect", return_value=client):
            result = app.chat_request({"preview_id": preview["preview_id"], "consent": True, "model_id": PROFILE.id})
        return result, client

    def test_explicit_region_is_in_preview_and_task_scope(self):
        preview = self.preview(scope={"region": "HK"})
        self.assertIn("香港", preview["content"][0]["text"])
        with patch("app.connect", return_value=client_with(turn(*COMPLETE_TERMS, region="US"))):
            app.chat_request({"preview_id": preview["preview_id"], "consent": True})
        self.assertEqual(self.store.snapshot(FIRST_CHAT)["context"]["scope"]["region"], "HK")
        with self.assertRaises(ValueError):
            self.preview(scope={"region": "not a valid region"})

    def test_preview_is_temporary_and_successful_turn_is_automatically_saved(self):
        preview = self.preview()
        self.assertEqual(self.store.list(), [])
        client = client_with(turn(*COMPLETE_TERMS))
        with patch("app.connect", return_value=client):
            result = app.chat_request({"preview_id": preview["preview_id"], "consent": True})
        self.assertTrue(result["saved"])
        self.assertEqual([row["id"] for row in self.store.list()], [FIRST_CHAT])
        self.assertEqual(client.create.call_args.kwargs["input"][0]["content"], preview["content"])
        self.assertNotIn("context", result)
        self.assertNotIn("pending_estimate", result)

    def test_previews_and_cancel_make_no_provider_calls(self):
        with patch("app.connect") as connect:
            preview = self.preview()
            self.sessions.cancel_preview(preview["preview_id"])
            with self.assertRaises(HistoryError):
                app.chat_request({"preview_id": preview["preview_id"], "consent": True})
            connect.assert_not_called()

    def test_preview_image_matches_provider_and_saved_attachment(self):
        profile = replace(PROFILE, protocol="chat", images=True)
        connection = Connection(profile, "")
        with patch("app.PROFILES.resolve", return_value=connection):
            preview = self.preview(message="", attachments=[upload("private-account-original.png", PNG)])
            client = connect_model(connection)
            output = turn()["output"][0]["content"][0]["text"]
            client.request = Mock(return_value={"choices": [{"finish_reason": "stop", "message": {"content": output}}]})
            with patch("app.connect", return_value=client):
                sent = app.chat_request({"preview_id": preview["preview_id"], "consent": True})
        prepared_image = next(p["image_url"] for p in preview["content"] if p["type"] == "input_image")
        body = client.request.call_args.args[1]
        outgoing_image = next(p["image_url"]["url"] for p in body["messages"][-1]["content"] if p["type"] == "image_url")
        self.assertEqual(outgoing_image, prepared_image)
        self.assertNotIn("private-account-original", json.dumps(body))
        self.sessions.save({"conversation_id": FIRST_CHAT, "revision": sent["revision"], "confirmed": True})
        saved = self.store.snapshot(FIRST_CHAT)["turns"][0]["files"]
        self.assertEqual(saved, [("attachment-1.png", base64.b64decode(prepared_image.split(",", 1)[1]))])

    def test_missing_consent_or_preview_cannot_bypass_gate(self):
        preview = self.preview()
        with patch("app.connect") as connect:
            for data in ({}, {"message": OFFER, "consent": True},
                         {"preview_id": preview["preview_id"], "consent": False}):
                with self.subTest(data=data), self.assertRaises((HistoryError, ValueError)):
                    app.chat_request(data)
            connect.assert_not_called()

    def test_preview_is_single_use_and_expires(self):
        first = self.preview()
        self.now += PREVIEW_TTL + 1
        with self.assertRaises(HistoryError):
            self.sessions.consume({"preview_id": first["preview_id"], "consent": True}, PROFILE)
        second = self.preview()
        draft = self.sessions.consume({"preview_id": second["preview_id"], "consent": True}, PROFILE)
        self.sessions.failed(draft)
        with self.assertRaises(HistoryError):
            self.sessions.consume({"preview_id": second["preview_id"], "consent": True}, PROFILE)

    def test_profile_change_and_new_materials_invalidate_previews(self):
        before = self.preview()
        with self.assertRaises(HistoryError):
            self.sessions.consume({"preview_id": before["preview_id"], "consent": True}, replace(PROFILE, base_url="https://different.invalid"))
        before = self.preview()
        self.preview(message="新材料")
        with self.assertRaises(HistoryError):
            self.sessions.consume({"preview_id": before["preview_id"], "consent": True}, PROFILE)

    def test_automatic_save_survives_idle_time_and_restart_with_files_and_context(self):
        entries = [{**entry, "source_id": "F1"} for entry in COMPLETE_TERMS]
        result, _ = self.send(turn(*entries), message="", attachments=[upload("private-original-name.png", PNG)])
        # An attachment without a calculation request still retains its review
        # controls, but must not manufacture a one-month cost example.
        self.assertIsNone(result["answer"]["estimate"])
        self.assertTrue(result["answer"]["reviews"])
        self.assertTrue(all(row["evidence"]["requires_review"] for row in result["answer"]["reviews"]))
        self.assertEqual(result["attachments"][0]["name"], "attachment-1.png")
        self.assertTrue(result["saved"])
        self.now += SESSION_TTL * 3
        self.sessions.reap()
        self.assertTrue(self.sessions.read(FIRST_CHAT)["saved"])
        self.assertIsNone(self.sessions.read(FIRST_CHAT)["expires_in"])
        reopened = Sessions(self.store)
        self.assertTrue(reopened.read(FIRST_CHAT)["saved"])
        self.assertEqual(reopened.attachment(FIRST_CHAT, 1, 1), ("attachment-1.png", "image/png", PNG))
        app.SESSIONS = reopened
        self.sessions = reopened
        decisions = [{"evidence_id": r["evidence_id"], "action": "confirm"} for r in result["answer"]["reviews"]]
        reviewed = app.confirm_request({"conversation_id": FIRST_CHAT, "turn": 1, "revision": result["revision"],
                                       "confirmed": True, "decisions": decisions})
        self.assertIsNone(reviewed["answer"]["estimate"])
        self.assertFalse(reviewed["answer"]["reviews"])
        plan = {"id": "C1", "label": "三个月费用", "purpose": "计划使用支出", "unit": "CNY",
                "expression": "first + renewal * (months - 1)", "assumptions": ["价格在三个月内不变。"],
                "inputs": [
                    {"name": "first", "value": "1", "unit": "CNY", "source_id": "R1", "quote": "首月 1 元"},
                    {"name": "renewal", "value": "25", "unit": "CNY", "source_id": "R2", "quote": "次月起每月 25 元"},
                    {"name": "months", "value": "3", "unit": "month", "source_id": "user", "quote": "按三个月算"},
                ]}
        def reply(paragraphs, calculations):
            return {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps({
                "paragraphs": paragraphs, "calculations": calculations, "follow_up": ""})}]}]}
        with patch("app.compose_answer", compose_answer):
            follow, client = self.send(
                turn(same_subscription=True, months=3, duration_intent="explicit", duration_quote="按三个月算", focus="cost"),
                message="按三个月算", writer_responses=(reply([], [plan]),
                    reply([{"text": "三个月共51元：首月1元，之后两个月每月25元。", "citations": ["C1", "R1", "R2"]}], [])))
        self.assertEqual(client.create.call_count, 3)
        self.assertIsNone(follow["answer"]["estimate"])
        self.assertEqual(follow["answer"]["reply"]["status"], "complete")
        self.assertEqual(follow["answer"]["calculations"][0]["status"], "complete")
        self.assertEqual(follow["answer"]["calculations"][0]["result"], "51.00")
        self.assertEqual(follow["answer"]["reply"]["sources"]["C1"]["method"], "计算工具")
        self.assertFalse(any(source["requires_review"] for _, _, source in self.store.snapshot(FIRST_CHAT)["context"]["findings"]))
        restored = Sessions(self.store).read(FIRST_CHAT)
        self.assertEqual(restored["turns"][-1]["answer"]["calculations"], follow["answer"]["calculations"])
        self.assertEqual(restored["turns"][-1]["answer"]["reply"], follow["answer"]["reply"])
        self.assertEqual(client.create.call_count, 3)

    def test_failed_turn_leaves_prior_state_unchanged_and_can_retry(self):
        first, _ = self.send()
        with self.assertRaises(ModelError):
            self.send(ModelError("模拟失败"), message="继续")
        self.assertEqual(self.sessions.read(FIRST_CHAT)["turns"][0]["answer"], first["answer"])
        self.assertEqual(self.sessions.read(FIRST_CHAT)["revision"], first["revision"])
        result, _ = self.send(turn(), message="重试")
        self.assertEqual(result["number"], 2)

    def test_review_preserves_public_web_citations_and_scope_notice(self):
        profile = replace(PROFILE, web=True)
        url, quote = "https://example.org/terms", "订阅首月 9 元。"
        client = client_with(turn(), cited_excerpt(quote, url), extracted(finding("first_price", "900", quote, "W1")))
        with patch("app.PROFILES.resolve", return_value=Connection(profile, "")), patch("app.PROFILES.listing", return_value={"web_model_id": profile.id}):
            preview = self.preview(message=url, update_kind="new_task")
            with patch("app.connect", return_value=client):
                sent = app.chat_request({"preview_id": preview["preview_id"], "consent": True})
        self.assertEqual(sent["answer"]["search"]["status"], "complete")
        process = [{"stage": "reading", "message": "正在读取公开条款", "seconds": 2}]
        self.sessions.sessions[FIRST_CHAT]["turns"][-1]["answer"]["analysis_process"] = process
        decisions = [{"evidence_id": item["evidence_id"], "action": "confirm"} for item in sent["answer"]["reviews"]]
        self.assertTrue(decisions)
        reviewed = app.confirm_request({
            "conversation_id": FIRST_CHAT, "revision": sent["revision"], "turn": 1,
            "confirmed": True, "decisions": decisions,
        })
        self.assertEqual(reviewed["answer"]["search"], sent["answer"]["search"])
        self.assertEqual(reviewed["answer"]["scope_notice"], sent["answer"]["scope_notice"])
        self.assertEqual(reviewed["answer"]["analysis_process"], process)
        restored = Sessions(self.store).read(FIRST_CHAT)["turns"][0]["answer"]
        self.assertEqual(restored["search"], sent["answer"]["search"])
        self.assertEqual(restored["scope_notice"], sent["answer"]["scope_notice"])
        self.assertEqual(restored["analysis_process"], process)

    def test_isolation_and_scope_change_keep_source_turn_numbers(self):
        self.send(scope={"service": "示例", "channel": "官网"})
        other, _ = self.send(turn(), SECOND_CHAT, message="新任务")
        self.assertIsNone(other["answer"]["estimate"])
        changed, client = self.send(turn(*COMPLETE_TERMS), scope={"channel": "App Store"})
        self.assertEqual(changed["number"], 2)
        self.assertTrue(all(s["turn"] == 2 for _, _, s in self.sessions.sessions[FIRST_CHAT]["context"]["findings"]))
        self.assertNotIn("已有依据", str(client.create.call_args.kwargs["input"]))
        self.assertEqual({row["id"] for row in self.store.list()}, {FIRST_CHAT, SECOND_CHAT})

    def test_ended_or_expired_session_rejects_late_result(self):
        for mode in ("end", "expire"):
            with self.subTest(mode=mode):
                identifier = FIRST_CHAT if mode == "end" else SECOND_CHAT
                preview = self.preview(identifier)
                draft = self.sessions.consume({"preview_id": preview["preview_id"], "consent": True}, PROFILE)
                analyzed = analyze_chat({"message": OFFER + TERMS, "consent": True}, lambda: client_with(turn(*COMPLETE_TERMS)))
                if mode == "end":
                    self.sessions.end({"conversation_id": identifier, "revision": 0})
                else:
                    self.now += SESSION_TTL + 1
                    self.sessions.reap()
                with self.assertRaises(HistoryError):
                    self.sessions.append(draft, analyzed, "fake")
                with self.assertRaises(HistoryError):
                    self.sessions.read(identifier)
                self.assertEqual(self.store.list(), [])

    def test_delete_cascades_and_inflight_result_cannot_resurrect(self):
        initial, _ = self.send(attachments=[upload("attachment.png", PNG)])
        saved = self.sessions.save({"conversation_id": FIRST_CHAT, "revision": initial["revision"], "confirmed": True})
        preview = self.preview(message="继续")
        draft = self.sessions.consume({"preview_id": preview["preview_id"], "consent": True}, PROFILE)
        analyzed = analyze_chat({"message": "继续", "consent": True}, lambda: client_with(turn()), previous=draft["previous"])
        self.sessions.end({"conversation_id": FIRST_CHAT, "revision": saved["revision"]}, delete=True)
        with self.assertRaises(HistoryError):
            self.sessions.append(draft, analyzed, "fake")
        with self.store.connection() as db:
            for table in ("conversations", "turns", "attachments"):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)

    def test_review_invalidates_stale_preview_and_revision(self):
        entries = [{**entry, "source_id": "F1"} for entry in COMPLETE_TERMS]
        sent, _ = self.send(turn(*entries), message="", attachments=[upload("a.png", PNG)])
        preview = self.preview(message="继续")
        review = {"conversation_id": FIRST_CHAT, "turn": 1, "revision": sent["revision"], "confirmed": True,
                  "decisions": [{"evidence_id": sent["answer"]["reviews"][0]["evidence_id"], "action": "confirm"}]}
        app.confirm_request(review)
        with self.assertRaises(HistoryError):
            app.confirm_request(review)
        with self.assertRaises(HistoryError):
            self.sessions.consume({"preview_id": preview["preview_id"], "consent": True}, PROFILE)

    def test_preview_limit_leaves_unsent_materials_out_of_history(self):
        with patch("sessions.MAX_PREVIEW_BYTES", 30):
            with self.assertRaises(HistoryError) as raised:
                self.preview()
        self.assertEqual(raised.exception.status, 413)
        self.assertEqual(self.store.list(), [])

    def test_saved_session_end_invalidates_old_inflight_reference(self):
        first, _ = self.send()
        saved = self.sessions.save({"conversation_id": FIRST_CHAT, "revision": first["revision"], "confirmed": True})
        preview = self.preview(message="继续")
        draft = self.sessions.consume({"preview_id": preview["preview_id"], "consent": True}, PROFILE)
        analyzed = analyze_chat({"message": "继续", "consent": True}, lambda: client_with(turn()), previous=draft["previous"])
        self.sessions.end({"conversation_id": FIRST_CHAT, "revision": saved["revision"]})
        self.sessions.read(FIRST_CHAT)  # Reopening must not revive the lease on the old state object.
        with self.assertRaises(HistoryError):
            self.sessions.append(draft, analyzed, "fake")
        self.assertEqual(len(self.store.read(FIRST_CHAT)["turns"]), 1)

    def test_legacy_history_does_not_infer_current_account_state(self):
        initial = analyze_chat({"message": OFFER + TERMS, "consent": True}, lambda: client_with(turn(*COMPLETE_TERMS)))
        legacy = dict(initial.context)
        for key in ("version", "observations", "task_id", "scope"):
            legacy.pop(key, None)
        initial.context.clear()
        initial.context.update(legacy)
        initial.answer.pop("task", None)
        self.store.append(FIRST_CHAT, initial, "旧版本")
        restored = self.sessions.read(FIRST_CHAT)
        self.assertTrue(restored["saved"])
        self.assertTrue(all(row["status"] == "unknown" for row in restored["turns"][0]["answer"]["task"]["items"]))
        self.assertNotIn("task", self.store.read(FIRST_CHAT)["turns"][0]["answer"])
        follow, _ = self.send(turn(), message="继续")
        state = next(item for item in follow["answer"]["task"]["items"] if item["field"] == "renewal_state")
        self.assertEqual(state["status"], "unknown")

    def test_legacy_uppercase_attachment_can_be_opened(self):
        initial = analyze_chat(
            {"message": "旧截图", "attachments": [upload("旧截图.PNG", PNG)], "consent": True},
            lambda: client_with(turn()),
        )
        self.store.append(FIRST_CHAT, initial, "旧版本")
        self.assertEqual(self.sessions.attachment(FIRST_CHAT, 1, 1), ("旧截图.PNG", "image/png", PNG))

    def test_legacy_pending_estimate_has_working_review_controls(self):
        entries = [{**entry, "source_id": "F1"} for entry in COMPLETE_TERMS]
        initial = analyze_chat(
            {"attachments": [upload("旧截图.PNG", PNG)], "consent": True},
            lambda: client_with(turn(*entries)),
        )
        for key in ("version", "observations", "task_id", "scope"):
            initial.context.pop(key, None)
        for _, _, evidence in initial.context["findings"]:
            evidence.pop("id", None)
        initial.answer.pop("task")
        initial.answer.pop("reviews")
        self.store.append(FIRST_CHAT, initial, "旧版本")
        restored = self.sessions.read(FIRST_CHAT)
        reviews = restored["turns"][0]["answer"]["reviews"]
        self.assertTrue(reviews)
        result = app.confirm_request({
            "conversation_id": FIRST_CHAT, "revision": restored["revision"], "turn": 1, "confirmed": True,
            "decisions": [{"evidence_id": item["evidence_id"], "action": "confirm"} for item in reviews],
        })
        self.assertEqual(result["answer"]["estimate"]["amount"], "1.00 元")
        self.assertEqual(self.store.read(FIRST_CHAT)["turns"][0]["answer"], json.loads(json.dumps(result["answer"])))

    def test_snapshot_revision_prevents_stale_writer(self):
        sent, _ = self.send()
        self.sessions.save({"conversation_id": FIRST_CHAT, "revision": sent["revision"], "confirmed": True})
        stale = self.store.snapshot(FIRST_CHAT)
        self.send(turn(), message="下一轮")
        with self.assertRaises(HistoryError):
            self.store.write_snapshot(FIRST_CHAT, stale, stale["revision"])

    def test_reopening_after_another_process_writes_recovers_latest_revision(self):
        initial, _ = self.send()
        other_process = Sessions(self.store)
        self.assertEqual(other_process.read(FIRST_CHAT)["revision"], initial["revision"])
        preview = other_process.preview({
            "conversation_id": FIRST_CHAT, "after_turn": 1, "revision": initial["revision"], "message": "旧草稿",
        }, PROFILE)
        latest, _ = self.send(turn(), message="另一窗口的新消息")
        self.assertEqual(other_process.read(FIRST_CHAT)["revision"], latest["revision"])
        self.assertEqual(other_process.read(FIRST_CHAT)["turns"][-1]["message"], "另一窗口的新消息")
        with self.assertRaises(HistoryError):
            other_process.consume({"preview_id": preview["preview_id"], "consent": True}, PROFILE)
        self.sessions.end({"conversation_id": FIRST_CHAT, "revision": latest["revision"]}, delete=True)
        with self.assertRaises(HistoryError):
            other_process.read(FIRST_CHAT)
