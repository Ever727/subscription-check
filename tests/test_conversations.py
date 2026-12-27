"""Pre-V3 history is a display-only snapshot, even in a mixed database."""

from base64 import b64encode
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from conversations import HistoryError
from storage.v3 import V3Service
from tests.test_v3_service import fixture, ident, send


LEGACY_SCHEMA = """
CREATE TABLE conversations (
    id TEXT PRIMARY KEY, title TEXT, updated_at INTEGER, last_turn INTEGER, context TEXT
);
CREATE TABLE turns (
    conversation_id TEXT REFERENCES conversations(id), number INTEGER, message TEXT,
    model_label TEXT, answer TEXT, pending_estimate TEXT, PRIMARY KEY(conversation_id, number)
);
CREATE TABLE attachments (
    conversation_id TEXT, turn INTEGER, position INTEGER, name TEXT, content BLOB,
    PRIMARY KEY(conversation_id, turn, position),
    FOREIGN KEY(conversation_id,turn) REFERENCES turns(conversation_id,number)
);
"""


class LegacyHistoryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.service = V3Service(self.root, demo_only=True)
        with self.service.history.connection() as db:
            db.executescript(LEGACY_SCHEMA)

    def seed(self, sid, context, answer, files=()):
        with self.service.history.connection() as db:
            db.execute("INSERT INTO conversations VALUES (?,?,?,?,?)", (sid, "旧会话", 1, 1, json.dumps(context)))
            db.execute("INSERT INTO turns VALUES (?,?,?,?,?,?)", (sid, 1, "旧问题", "示例", json.dumps(answer), None))
            db.executemany("INSERT INTO attachments VALUES (?,?,?,?,?)",
                           ((sid, 1, i, name, raw) for i, (name, raw) in enumerate(files, 1)))

    def test_v1_only_shows_public_reply_and_falls_back_to_last_turn(self):
        sid = "a" * 32
        self.seed(sid, {}, {"reply": {"paragraphs": [{"text": "第一段"}, {"text": "第二段"}]},
                            "context": "internal"}, [("private.txt", b"internal")])
        legacy = self.service.read(sid)
        self.assertTrue(legacy["legacy"])
        self.assertEqual(legacy["revision"], 1)
        self.assertEqual(legacy["turns"][0]["result"]["answer"], "第一段\n第二段")
        self.assertNotIn("internal", str(legacy))
        self.service.end(ident(legacy), delete=True)
        self.assertEqual(self.service.list()["conversations"], [])

    def test_legacy_and_current_sessions_remain_isolated_after_restart(self):
        versions = ("agent-v2", "agent-v2.5", "agent-v2.5-r2", "agent-v2.5-r3")
        png = (Path(__file__).resolve().parents[1] / "docs/acceptance/images/01-active.png").read_bytes()
        for i, version in enumerate(versions):
            self.seed(str(i) * 32, {"version": version, "_revision": 4},
                      {"demo": True, "result": {"answer": "已发布的答复", "draft": "internal"},
                       "materials": [{"label": "附件", "kind": "text"},
                                     {"label": "图片", "kind": "image", "page": 2}]},
                      [("terms.txt", "月费".encode()), ("shot.png", png)])
        s = self.service
        current = s.save(ident(send(s, s.preview(fixture(s.new())))))
        s = V3Service(self.root, demo_only=True)
        saved = s.list()["conversations"]
        self.assertEqual(len(saved), 5)
        self.assertEqual(saved[0]["id"], current["id"])
        for i, version in enumerate(versions):
            with self.subTest(version=version):
                session = s.read(str(i) * 32)
                self.assertTrue(session["legacy"])
                self.assertEqual(session["revision"], 4)
                self.assertNotIn("internal", str(session))
                turn, = session["turns"]
                self.assertEqual(turn["message"], "旧问题")
                self.assertEqual(turn["result"]["answer"], "已发布的答复")
                text, image = turn["materials"]
                self.assertEqual(text["content"], "月费")
                self.assertEqual(image["page"], 2)
                self.assertEqual(image["content"], "data:image/png;base64," + b64encode(png).decode())
                for action in (s.preview, s.save, s.select_task, s.change_memory):
                    with self.assertRaises(HistoryError) as exc:
                        action(fixture(session))
                    self.assertEqual(exc.exception.status, 409)
                s.end(ident(session), delete=True)
                with self.assertRaises(HistoryError):
                    s.read(session["id"])
        with s.history.connection() as db:
            for name in ("conversations", "turns", "attachments"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {name}").fetchone()[0], 0)
        self.assertEqual(s.read(current["id"]), current)
        self.assertEqual(s.list()["conversations"], saved[:1])

    def test_external_revision_blocks_stale_delete(self):
        sid = "b" * 32
        self.seed(sid, {}, {"reply": "已保存"})
        stale = self.service.read(sid)
        with self.service.history.connection() as db:
            db.execute("UPDATE conversations SET context=? WHERE id=?", (json.dumps({"_revision": 3}), sid))
        with self.assertRaises(HistoryError):
            self.service.end(ident(stale), delete=True)
        with self.assertRaises(HistoryError):
            self.service.history.delete(sid, expected_revision=1)
        self.assertEqual(self.service.read(sid)["revision"], 3)

    def test_old_web_evidence_is_readable_without_task_state(self):
        sid = "c" * 32
        page = {"kind": "web", "label": "官网", "content": "原文", "url": "https://example.com/"}
        self.seed(sid, {"version": "agent-v2.5-r3"},
                  {"materials": [], "result": {"answer": "已发布", "state": {
                      "sources": [page], "task_delta": {"text": "internal"}}}})
        session = self.service.read(sid)
        self.assertEqual(session["contract_version"], "v2.5-r3")
        self.assertEqual(session["turns"][0]["materials"], [page])
        self.assertNotIn("internal", str(session))
        self.assertEqual(self.service.tasks(sid)["tasks"], [])

    def test_v3_write_cannot_take_legacy_identifier(self):
        s = self.service
        current = send(s, s.preview(fixture(s.new(temporary=True))))
        self.seed(current["id"], {}, {"reply": "已保存"})
        with self.assertRaises(HistoryError) as exc:
            s.save(ident(current))
        self.assertEqual(exc.exception.status, 409)
        self.assertTrue(V3Service(self.root).read(current["id"])["legacy"])
