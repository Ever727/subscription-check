"""D2: a repair and its independent review stay inside the original consent."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest

from agent.budget import MAX_SECONDS
from agent.demo import reply
from conversations import HistoryError
from storage.service import Service, SESSION_TTL
from tests.acceptance.scenarios import FakeClock, ScriptedTransport
from tests.test_authorization_v25 import neutral, proposal, question, review, text_file
from tests.test_service_v2 import attachment, session_data, start_data, wait_for


FIRST = "本期已约课程可用。"
SECOND = "收藏到期后保留。"
PROMPT = "核对权益和收藏"


def repair_script(*, inherited=False, override=None):
    draft = proposal("权益", FIRST)
    if inherited:
        draft["new_questions"] = [question("收藏")]
        draft["targets"] = ["Q1", "new.1"]
        draft["claims"][0]["targets"] = ["Q1"]
    else:
        draft["new_questions"].append(question("收藏"))
        draft["targets"].append("new.2")
    issue = {"code": "missing_answer", "targets": ["Q2"], "affected": ["Q2"],
             "sources": ["E2"], "next": "repair"}
    change = {"issue_id": "I1", "base_revision": 1, "action": "revise",
              "claim": {"text": SECOND, "refs": [{"id": "E2", "quote": SECOND}]}}
    change.update(override or {})
    final = review(decisions=[{"id": f"C{n}", "verdict": "SUPPORTED"} for n in (1, 2)],
                   coverage=[{"target": f"Q{n}", "state": "answered", "by": [f"C{n}"]} for n in (1, 2)])
    steps = [reply(draft), review(issues=[issue]), reply(change), final]
    for index, step in enumerate(steps):
        step["choices"][0]["message"]["reasoning_content"] = f"PRIVATE-REASONING-{index}"
    return steps


def send(service, preview):
    token = service.start(start_data(preview))["job_id"]
    return wait_for(service.jobs, token)["result"]


class RepairAuthorizationTests(unittest.TestCase):
    def setup_script(self, *steps):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.clock = FakeClock()
        self.wire = ScriptedTransport(*steps)
        self.service = Service(self.path, v25=True, client_factory=self.wire.client_factory, clock=self.clock)
        return self.service.new()

    def preview(self, session, message=PROMPT, **changes):
        return self.service.preview({**session_data(session), "message": message,
                                     "attachments": [text_file(FIRST + SECOND)], **changes})

    def test_repair_and_recheck_use_only_consent_filtered_originals(self):
        follow = reply(tool="ask_user", args={"targets": ["Q1"], "field": "page"})
        session = self.setup_script(neutral("权益"), follow, *repair_script(inherited=True))
        session = send(self.service, self.preview(session, "权益", attachments=[
            text_file("月费SUPERSEDED-VALUE，SELECTED-PASSAGE")]))
        correction = self.preview(session, "OMITTED-CORRECTION", mode="correction", history_selection=[1],
                                  correction={"old": "SUPERSEDED-VALUE", "new": "OMITTED-NEW",
                                              "basis": "OMITTED-BASIS"},
                                  attachments=[attachment("images/01-active.png", page=7),
                                               text_file("OMITTED-ATTACHMENT")])
        hidden_png = correction["materials"][0]["content"]
        session = send(self.service, correction)
        preview = self.preview(session, history_selection=[1], attachments=[
            text_file(FIRST + SECOND), attachment("images/02-closed.png", page=8)])
        approved_png = preview["materials"][1]["content"]
        self.assertTrue(hidden_png != approved_png, "fixture images must differ")
        self.assertIn("SELECTED-PASSAGE", str(preview["history"]))
        self.assertNotIn("SUPERSEDED-VALUE", str(preview))
        self.assertNotIn("OMITTED-", str(preview))
        session = send(self.service, preview)
        result = session["turns"][-1]["result"]
        self.assertEqual(len(self.wire.sent), 6)
        self.assertEqual([c["text"] for c in result["claims"]], [FIRST, SECOND])
        self.assertNotIn("PRIVATE-REASONING-", str(session))
        packets = []
        for request in self.wire.sent[-2:]:
            self.assertFalse(request.get("tools"))
            self.assertEqual([m["role"] for m in request["messages"]], ["system", "user"])
            body = json.dumps(request, ensure_ascii=False)
            for secret in ("SUPERSEDED-VALUE", "OMITTED-", "PRIVATE-REASONING-", "reasoning_content",
                           "unselected-name", "ORIGINAL-NAME"):
                self.assertFalse(secret in body, f"unexpected request field: {secret}")
            self.assertFalse(hidden_png.split(",", 1)[-1] in body, "unselected historical image")
            content = request["messages"][-1]["content"]
            if isinstance(content, list):
                images = [p["image_url"]["url"] for p in content if p["type"] == "image_url"]
                self.assertEqual(images, [approved_png])
                content = content[0]["text"]
            packets.append(json.loads(content))
        repair, recheck = packets
        self.assertEqual(repair["phase"], "repair")
        self.assertEqual(repair["base_revision"], 1)
        self.assertEqual([(i["issue_id"], i["targets"], i["sources"]) for i in repair["issues"]],
                         [("I1", ["Q2"], ["E2"])])
        self.assertIn(SECOND, str(repair))
        self.assertEqual((recheck["phase"], recheck["revision"]), ("recheck", 2))
        self.assertFalse({"issues", "coverage", "decisions", "review_status"}.intersection(recheck))
        self.assertIn("SELECTED-PASSAGE", str(recheck))
        self.assertTrue(approved_png in str(self.wire.sent[-1]), "missing approved page in independent review")
        self.assertEqual([q["id"] for q in recheck["questions"]], ["Q1", "Q2"])
        self.assertEqual([(c["id"], c["text"]) for c in recheck["claims"]], [("C1", FIRST), ("C2", SECOND)])

    def assert_first_only(self, session):
        result = session["turns"][-1]["result"]
        self.assertEqual(result["repair"]["published_revision"], 1)
        self.assertEqual([c["text"] for c in result["claims"]], [FIRST])
        self.assertNotIn(SECOND, result["answer"])
        self.assertNotEqual(result["questions"][1]["state"], "answered")
        self.assertNotIn("PRIVATE-REASONING-", str(result))
        self.assertEqual(self.service.read(session["id"]), session)
        # The original document can still contain SECOND. Only Q1 has a verified extract.
        next_turn = self.preview(session, "继续", attachments=[], history_selection=[1])
        self.assertEqual(next_turn["questions"][0]["extract"]["quote"], FIRST)
        self.assertNotIn("extract", next_turn["questions"][1])

    def test_repair_cannot_extend_its_grant_to_other_approved_materials_or_revisions(self):
        # E3 even contains the same passage as E2. Authorization is by source, not string match.
        cases = {"other_text": {"claim": {"text": SECOND, "refs": [{"id": "E3", "quote": SECOND}]}},
                 "other_image": {"claim": {"text": "已关闭", "refs": [
                     {"id": "E4", "quote": "已关闭", "region": "状态栏"}]}},
                 "old_revision": {"base_revision": 0}, "wrong_issue": {"issue_id": "I2"}}
        for reason, override in cases.items():
            with self.subTest(reason=reason):
                session = self.setup_script(*repair_script(override=override))
                preview = self.preview(session, attachments=[text_file(FIRST + SECOND), text_file(SECOND),
                                                            attachment("images/02-closed.png", page=2)])
                session = send(self.service, preview)
                self.assertEqual(len(self.wire.sent), 3)
                self.assertEqual(session["turns"][-1]["result"]["repair"]["outcome"], "repair_invalid")
                self.assert_first_only(session)

    def start_held(self, session, number):
        entered, release = self.wire.hold(len(self.wire.sent) + number)
        token = self.service.start(start_data(self.preview(session)))["job_id"]
        self.addCleanup(release.set)
        deadline = monotonic() + 3
        while not entered.wait(.02) and monotonic() < deadline:
            if not self.service.jobs.active:
                break
        self.assertTrue(entered.is_set(), f"did not reach request {number}")
        return token, release

    def wait_idle(self):
        deadline = monotonic() + 3
        while self.service.jobs.active and monotonic() < deadline:
            sleep(.005)
        self.assertEqual(self.service.jobs.active, 0)

    def test_invalidation_during_repair_or_recheck_cannot_write_back(self):
        for action in ("cancel", "delete", "expire", "expire_saved", "revision"):
            for number in (3, 4):
                with self.subTest(action=action, number=number):
                    session = self.setup_script(neutral("原任务"), *repair_script())
                    session = send(self.service, self.preview(session, "原任务", attachments=[
                        attachment("images/01-active.png", page=7)]))
                    if action != "expire":
                        session = self.service.save(session_data(session))
                    identifier = session["id"]
                    token, release = self.start_held(session, number)
                    try:
                        if action == "cancel":
                            self.service.jobs.cancel(token)
                        elif action == "delete":
                            with self.service.history.connection() as db:
                                self.assertEqual(db.execute("SELECT COUNT(*) FROM attachments").fetchone()[0], 1)
                            self.service.end(session_data(session), delete=True)
                        elif action in ("expire", "expire_saved"):
                            self.clock.advance(SESSION_TTL)
                            self.service.reap()
                        else:
                            # A second process successfully commits a different turn on the same version.
                            other = ScriptedTransport(neutral("并发更新"))
                            peer = Service(self.path, v25=True, client_factory=other.client_factory, clock=self.clock)
                            current = peer.read(identifier)
                            updated = send(peer, peer.preview({**session_data(current), "message": "并发更新"}))
                            self.assertGreater(updated["revision"], session["revision"])
                            session = updated
                    finally:
                        release.set()
                    self.wait_idle()
                    self.assertEqual(len(self.wire.sent), 1 + number)
                    if action in ("cancel", "revision"):
                        job = self.service.jobs.read(token)
                        self.assertEqual(job["status"], "cancelled")
                        self.assertNotIn("result", job)
                    else:
                        self.assertNotIn(identifier, self.service.sessions)
                        with self.assertRaises(HistoryError):
                            self.service.jobs.read(token)
                    if action in ("cancel", "revision", "expire_saved"):
                        self.assertEqual(self.service.read(identifier), session)
                        restored = Service(self.path, v25=True, client_factory=self.wire.client_factory)
                        self.assertEqual(restored.read(identifier), session)
                    else:
                        with self.assertRaises(HistoryError):
                            self.service.read(identifier)
                        if action == "delete":
                            with self.service.history.connection() as db:
                                for table in ("conversations", "turns", "attachments"):
                                    self.assertFalse(db.execute(f"SELECT 1 FROM {table}").fetchone())
                        else:
                            self.assertFalse(self.service.history.path.exists())

    def test_timeout_never_publishes_an_unreviewed_or_late_repair(self):
        for reason in ("provider", "turn_limit"):
            for number in (3, 4):
                with self.subTest(reason=reason, number=number):
                    steps = repair_script()
                    if reason == "provider":
                        steps[number - 1] = TimeoutError()
                    session = self.setup_script(*steps)
                    token, release = self.start_held(session, number)
                    if reason == "turn_limit":
                        self.clock.advance(MAX_SECONDS)
                    release.set()
                    session = wait_for(self.service.jobs, token)["result"]
                    self.assertEqual(len(self.wire.sent), number)
                    self.assert_first_only(session)
