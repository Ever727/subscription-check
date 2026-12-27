"""Integration coverage for opt-out, local persistence and restoring a V3 task."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from conversations import HistoryError
from storage.local import SESSION_TTL
from storage.v3 import V3Service
from tests.test_v3_service import fixture, ident, send, response


class IntegratedHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_first_commit_only_persists_then_reloads_and_deletes(self):
        now = [0]
        s = V3Service(self.root, demo_only=True, clock=lambda: now[0])
        self.assertTrue(s.config()["autosave"])
        session = s.new()
        preview = s.preview(fixture(session))
        self.assertTrue(preview["autosave"])
        s.discard(preview)
        self.assertFalse(s.history.path.exists())
        first = send(s, s.preview(fixture(session)))
        self.assertTrue(first["saved"])
        sid = first["id"]
        self.assertEqual([x["id"] for x in s.list()["conversations"]], [sid])
        now[0] += SESSION_TTL + 1
        s.reap()
        self.assertNotIn(sid, s.sessions)
        self.assertEqual(s.read(sid), first)
        s = V3Service(self.root, demo_only=True)
        second = send(s, s.preview(fixture(s.read(sid), 1)))
        self.assertIn("183 元", second["turns"][1]["result"]["answer"])
        self.assertEqual(V3Service(self.root).read(sid), second)
        s.end(ident(second), delete=True)
        with s.history.connection() as db:
            for name in ("sessions", "tasks", "turns", "sources", "events"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM v3_{name}").fetchone()[0], 0)
        with self.assertRaises(HistoryError):
            V3Service(self.root).read(sid)

    def test_temporary_only_becomes_persistent_after_save(self):
        s = V3Service(self.root, demo_only=True)
        session = s.new(temporary=True)
        p = s.preview(fixture(session))
        self.assertFalse(p["autosave"])
        first = send(s, p)
        self.assertFalse(s.history.path.exists())
        self.assertEqual(s.list()["conversations"], [])
        with self.assertRaises(HistoryError):
            V3Service(self.root).read(first["id"])
        saved = s.save(ident(first))
        self.assertNotIn("temporary", saved)
        self.assertTrue(s.preview(fixture(saved, 1))["autosave"])
        self.assertEqual(V3Service(self.root).read(first["id"]), saved)

    def test_real_mode_mocked_transport_supports_attachments_without_question(self):
        s = V3Service(self.root, key="synthetic")
        data = {**fixture(s.new()), "demo":False, "message":""}
        with patch("model_api.ModelClient.request", side_effect=[
                response("前3个月每月16元。〔E1〕"),
                response({"decision":"approve","outcome":"answered"})]) as model:
            p = s.preview(data)
            self.assertIn("附件", p["message"])
            model.assert_not_called()
            result = send(s, p)
            self.assertEqual(model.call_count, 2)
        self.assertTrue(result["saved"])
        self.assertEqual(V3Service(self.root).read(result["id"]), result)

    def test_custom_model_and_web_evidence_survive_a_restart_together(self):
        from tests.test_auto_web import PublicWeb, REQUEST, PAGE, send_approved
        from tests.test_custom_models import CHAT
        from tests.test_v3_runtime import Wire, YES, tool

        web = PublicWeb()
        s = V3Service(self.root, transport=web)
        config = s.model_action("/api/models/save", {**CHAT, "auth":"none", "api_key":"",
                                                     "base_url":"http://127.0.0.1:11434/v1"})
        text = "可以取消。〔W1_1〕\n\n## 条款细节\n\n请核对购买渠道。〔W1_1〕"
        wire = Wire([tool("propose_search", service="B 站大会员", keywords="退款 取消"),
                     tool("read_webpage", link="L1"), text, YES, text, YES])
        with patch("model_api.ModelClient.request", side_effect=wire) as client:
            draft = s.preview({**ident(s.new()), "demo":False, "auto_web":True, "message":REQUEST})
            self.assertEqual(draft["profile_id"], config["custom_id"])
            self.assertTrue(draft["scope"]["auto"])
            self.assertFalse(draft["scope"]["web"])
            client.assert_not_called()
            self.assertEqual(web.queries + web.pages, [])
            first = send_approved(s, draft)
            self.assertTrue(first["saved"])
            self.assertEqual(web.queries, ["B 站大会员 退款 取消"])
            self.assertEqual(web.pages, [PAGE])
            s = V3Service(self.root, prefer_saved=True, transport=web)
            prior = s.read(first["id"])
            restored = prior["turns"][0]["result"]
            self.assertEqual(restored["answer"], text)
            self.assertIs(restored["review"]["fold_details"], True)
            self.assertNotIn("visible_answer", restored)
            self.assertEqual(s.config()["custom_id"], config["custom_id"])
            draft = s.preview({**ident(prior), "demo":False, "auto_web":True,
                               "message":"不要联网，直接引用上次的依据。", "history_selection":[1],
                               "scope":{"service":"B 站大会员"}})
            self.assertFalse(draft["scope"]["web"])
            second = send(s, draft)
            self.assertEqual(client.call_count, 6)
        self.assertEqual(len(web.queries), 1)
        self.assertEqual(web.pages, [PAGE])
        self.assertEqual(second["turns"][1]["result"]["citations"][0]["label"], "W1_1")
        self.assertEqual(V3Service(self.root).read(first["id"]), second)
