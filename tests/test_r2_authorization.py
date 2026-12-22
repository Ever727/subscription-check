"""Fault injection across R2 previews, provider requests, repair, SQLite and deletion."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from agent.demo import reply
from agent.state import R2
from conversations import HistoryError
from previews import MAX_PREVIEW_BYTES, PREVIEW_TTL
from storage.history import material_size
from storage.service import MAX_SESSION_BYTES, SESSION_TTL, Service
from tests.acceptance.scenarios import FakeClock, ScriptedTransport
from tests.test_authorization_v25 import question, text_file
from tests.test_repair_authorization_v25 import send
from tests.test_service_v2 import attachment, session_data, start_data


PROMPT = "关闭续费后收藏会怎样"
RULE = "同一套餐仍可查看。试用用户的收藏保留 30 天。"


def clarify(anchor=None):
    return reply(tool="ask_user", args={"question": question(anchor) if anchor else {"id": "Q1"},
                                        "field": "page"})


def repair_steps(*, historical=False):
    """Request numbers 1, 3, 4 and 5 exercise investigation, review, repair and recheck."""
    q = {"id": "Q1"} if historical else question(PROMPT)
    draft = {"answers": [{"question": q, "claims": [
        {"text": "同一套餐仍可查看。", "refs": [{"id": "E2", "quote": "同一套餐仍可查看"}]},
        {"text": "试用用户的收藏保留 60 天。", "refs": [{"id": "E2", "quote": "试用用户的收藏保留 30 天"}]}]}]}
    first = {"goals": [{"id": "Q1", "status": "partial"}],
             "decisions": [{"id": "C1", "verdict": "SUPPORTED"}, {"id": "C2", "verdict": "INSUFFICIENT"}],
             "issues": [{"code": "missing_binding", "affected": ["C2"], "sources": ["R2"], "next": "repair"}]}
    correction = {"issue_id": "I1", "base_revision": 1, "action": "revise",
                  "claim": {"text": "试用用户的收藏保留 30 天。", "refs": [{"id": "R2"}]}}
    final = {"goals": [{"id": "Q1", "status": "complete"}], "issues": [],
             "decisions": [{"id": k, "verdict": "SUPPORTED"} for k in ("C1", "C2")]}
    return [reply(tool="list_evidence", args={}), reply(draft), reply(first), reply(correction), reply(final)]


class R2Authorization(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("providers.deepseek.DeepSeek.request", side_effect=AssertionError("real model")))
        self.enterContext(patch("web_tools._request", side_effect=AssertionError("real web")))

    def begin(self, *steps):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.clock = FakeClock()
        self.wire = ScriptedTransport(*steps)
        self.service = self.peer()
        session = self.service.new()
        self.assertEqual(session["contract_version"], "v2.5-r2")
        return session

    def peer(self, *steps):
        factory = ScriptedTransport(*steps).client_factory if steps else self.wire.client_factory
        return Service(self.path, v25=R2, client_factory=factory, clock=self.clock)

    def preview(self, session, message=PROMPT, **kw):
        return self.service.preview({**session_data(session), "message": message, **kw})

    def test_wrong_or_replaced_grant_cannot_send(self):
        session = self.begin(clarify(PROMPT))
        with self.assertRaises(ValueError):
            self.preview(session, scope={"web": True})
        with self.assertRaises(ValueError):
            self.service.start(start_data(self.preview(session), consent=False))
        with self.assertRaises(ValueError):
            self.service.start(start_data(self.preview(session), attachments=[]))
        old = self.preview(session, attachments=[attachment("images/01-active.png", page=1)])
        self.preview(session, attachments=[attachment("images/02-closed.png", page=1)])
        with self.assertRaises(HistoryError):
            self.service.start(start_data(old))
        for key, value in (("recipient", "changed"), ("model", "changed"), ("controlled", False),
                           ("budget", {}), ("contract_version", "v2.5")):
            grant = self.preview(session)
            with self.subTest(key=key), patch.object(self.service, "config",
                                                      return_value={**self.service.config(), key: value}):
                with self.assertRaises(ValueError):
                    self.service.start(start_data(grant))
            with self.assertRaises(HistoryError):
                self.service.start(start_data(grant))
        grant = self.preview(session)
        self.clock.advance(PREVIEW_TTL)
        with self.assertRaises(HistoryError):
            self.service.start(start_data(grant))
        self.assertFalse(self.wire.sent)
        approved = self.preview(session)
        send(self.service, approved)
        with self.assertRaises(HistoryError):
            self.service.start(start_data(approved))
        self.assertEqual(len(self.wire.sent), 1)
        self.assertFalse(self.service.history.path.exists())

    def test_masked_historical_text_and_same_name_images_stay_filtered_through_recheck(self):
        session = self.begin(clarify(PROMPT), clarify(), clarify(), *repair_steps(historical=True))
        files = [attachment("images/01-active.png", page=6), attachment("images/02-closed.png", page=7),
                 text_file("SUPERSEDED-PRICE，VISIBLE-FRAGMENT")]
        self.assertEqual(files[0]["name"], files[1]["name"])
        p = self.preview(session, attachments=files)
        removed, retained, text = p["materials"]
        self.assertNotEqual(removed["source_id"], retained["source_id"])
        self.assertFalse(removed["content"] == retained["content"])
        session = send(self.service, p)
        image_edit = dict(old="OLD-STATUS", new="OMITTED-STATUS", basis="OMITTED-IMAGE-BASIS",
                          source_id=removed["source_id"], version=1, region="状态栏")
        session = send(self.service, self.preview(session, "OMITTED-SECOND", mode="correction",
                                                 history_selection=[1], correction=image_edit))
        text_edit = dict(old="SUPERSEDED-PRICE", new="OMITTED-PRICE", basis="OMITTED-PRICE-BASIS",
                         source_id=text["source_id"], version=1)
        session = send(self.service, self.preview(session, "OMITTED-THIRD", mode="correction",
                                                 history_selection=[1], correction=text_edit))
        prior = self.preview(session, history_selection=[1, 2, 3])
        self.assertIn("OMITTED-STATUS", str(prior["history"]))
        self.assertIn("OMITTED-PRICE", str(prior["history"]))
        final = self.preview(session, history_selection=[1], attachments=[text_file(RULE)])
        with self.assertRaises(HistoryError):
            self.service.start(start_data(prior))
        self.assertEqual(len(self.wire.sent), 3)
        visible = final["history"][0]["materials"]
        self.assertEqual([row["source_id"] for row in visible], [retained["source_id"], text["source_id"]])
        self.assertTrue(visible[0]["content"] == retained["content"])
        self.assertIn("VISIBLE-FRAGMENT", visible[1]["content"])
        for token in ("OMITTED-", "SUPERSEDED-PRICE", removed["content"]):
            self.assertFalse(token in str(final))
        session = send(self.service, final)
        result = session["turns"][-1]["result"]
        self.assertTrue(result["repair"]["recovered"])
        self.assertEqual(result["contract_version"], R2)
        self.assertIn("30 天", result["answer"])
        self.assertNotIn("60 天", result["answer"])
        self.assertEqual(len(self.wire.sent), 8)
        for n, body in enumerate(self.wire.sent[3:], 1):
            raw = json.dumps(body, ensure_ascii=False)
            for token in ("OMITTED-", "SUPERSEDED-PRICE", "ORIGINAL-NAME", "unselected-name",
                          removed["content"].split(",", 1)[1]):
                self.assertFalse(token in raw, f"unauthorized material in request {n}")
            content = body["messages"][1]["content"]
            urls = [row["image_url"]["url"] for row in content if row["type"] == "image_url"]
            self.assertTrue(urls == [retained["content"]])
            data = json.loads(content[0]["text"])
            self.assertIn("VISIBLE-FRAGMENT", str(data["documents"]))
            if n >= 3:
                self.assertEqual(data["phase"], {3: "review", 4: "repair", 5: "recheck"}[n])
                self.assertFalse(body.get("tools"))
                self.assertEqual(len(body["messages"]), 2)
        self.assertFalse(self.service.history.path.exists())
        saved = self.service.save(session_data(session))
        restored = self.peer().read(saved["id"])
        self.assertTrue(restored == saved)
        self.assertTrue(restored["turns"][0]["materials"][1]["content"] == retained["content"])
        legacy = Service(self.path, v25=True, client_factory=self.wire.client_factory)
        self.assertTrue(legacy.read(saved["id"])["legacy"])
        with self.assertRaises(HistoryError):
            legacy.preview({**session_data(saved), "message": "跨版本继续"})
        self.assertEqual(len(self.wire.sent), 8)

    def test_idle_session_and_pending_preview_expire_without_saving(self):
        self.assertEqual((SESSION_TTL, PREVIEW_TTL), (3600, 300))
        session = self.begin(clarify(PROMPT))
        session = send(self.service, self.preview(session))
        identifier = session["id"]
        self.clock.advance(SESSION_TTL-1)
        self.service.reap()
        self.assertIn(identifier, self.service.sessions)
        pending = self.preview(session)
        self.clock.advance(SESSION_TTL)
        self.service.reap()
        self.assertNotIn(identifier, self.service.sessions)
        self.assertNotIn(identifier, self.service.previews.pending)
        with self.assertRaises(HistoryError):
            self.service.start(start_data(pending))
        self.assertEqual(len(self.wire.sent), 1)
        self.assertFalse(self.service.history.path.exists())

    def test_cumulative_50_mib_uses_utf8_bytes_and_never_spills_to_disk(self):
        self.assertEqual(MAX_SESSION_BYTES, 50 * 1024 * 1024)
        self.assertEqual(MAX_PREVIEW_BYTES, MAX_SESSION_BYTES)
        session = self.begin(clarify("a"), clarify("界"))
        session = send(self.service, self.preview(session, "a"))
        # Seed historical bytes without hundreds of model calls. Identical immutable
        # chunks share memory, while the real material counter measures every copy.
        previous = self.service.sessions[session["id"]][0]["turns"][0]
        size = MAX_SESSION_BYTES - material_size(previous) - len("界".encode())
        blocks, tail = divmod(size, 1024 * 1024)
        previous["result"]["state"]["sources"] = (
            [{"content": "x" * (1024 * 1024)}] * blocks + [{"content": "x" * tail}])
        self.assertEqual(material_size(previous), MAX_SESSION_BYTES - 3)
        with self.assertRaises(HistoryError) as exc:
            self.preview(session, "界a")
        self.assertEqual(exc.exception.status, 413)
        session = send(self.service, self.preview(session, "界"))
        self.assertEqual(sum(map(material_size, session["turns"])), MAX_SESSION_BYTES)
        with self.assertRaises(HistoryError) as exc:
            self.preview(session, "x")
        self.assertEqual(exc.exception.status, 413)
        self.assertEqual(len(self.wire.sent), 2)
        self.assertFalse(self.service.history.path.exists())

    def test_superseded_jobs_are_discarded_across_all_model_stages(self):
        for action in ("cancel", "delete", "expire", "expire_saved", "revision"):
            for stage, number in (("investigation", 1), ("review", 3), ("repair", 4), ("recheck", 5)):
                with self.subTest(action=action, stage=stage):
                    self._invalidate(action, number)

    def _invalidate(self, action, number):
        session = self.begin(clarify("首轮"), *repair_steps())
        session = send(self.service, self.preview(session, "首轮", attachments=[
            attachment("images/01-active.png", page=2)]))
        if action != "expire":
            session = self.service.save(session_data(session))
        identifier = session["id"]
        entered, release = self.wire.hold(number + 1)
        preview = self.preview(session, attachments=[text_file(RULE)])
        token = self.service.start(start_data(preview))["job_id"]
        try:
            self.assertTrue(entered.wait(3), "script did not reach the requested stage")
            if action == "cancel":
                self.service.jobs.cancel(token)
            elif action == "delete":
                self.service.end(session_data(session), delete=True)
            elif action.startswith("expire"):
                self.clock.advance(SESSION_TTL)
                self.service.reap()
            else:
                other = self.peer(clarify("并发更新"))
                updated = send(other, other.preview({**session_data(session), "message": "并发更新"}))
                self.assertEqual(updated["revision"], session["revision"]+1)
                session = updated
        finally:
            release.set()
        deadline = monotonic() + 3
        while self.service.jobs.active and monotonic() < deadline:
            sleep(.005)
        self.assertEqual(self.service.jobs.active, 0)
        self.assertEqual(len(self.wire.sent), number + 1)
        if action in ("cancel", "revision"):
            job = self.service.jobs.read(token)
            self.assertEqual(job["status"], "cancelled")
            self.assertNotIn("result", job)
        else:
            self.assertNotIn(identifier, self.service.sessions)
            with self.assertRaises(HistoryError):
                self.service.jobs.read(token)
        if action in ("cancel", "expire_saved", "revision"):
            self.assertTrue(self.service.read(identifier) == session)
            self.assertTrue(self.peer().read(identifier) == session)
        else:
            with self.assertRaises(HistoryError):
                self.service.read(identifier)
            if action == "delete":
                with self.service.history.connection() as db:
                    for table in ("conversations", "turns", "attachments"):
                        self.assertFalse(db.execute(f"SELECT 1 FROM {table}").fetchone())
            else:
                self.assertFalse(self.service.history.path.exists())
