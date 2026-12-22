"""Exercise V2.5 through the service, including both sides of a blocked provider call."""
from base64 import b64encode
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from agent.demo import reply
from conversations import HistoryError
from storage.service import Service, SESSION_TTL
from tests.acceptance.scenarios import FakeClock, ScriptedTransport
from tests.test_service_v2 import attachment, session_data, start_data, wait_for


def text_file(body):
    return {"name": "unselected-name.txt", "data": b64encode(body.encode()).decode()}


def question(quote):
    return {"intent": quote, "anchors": [{"id": "E1", "quote": quote}]}


def proposal(prompt, quote, source="E2"):
    return {"new_questions": [question(prompt)], "targets": ["new.1"], "gaps": [],
            "claims": [{"text": quote, "targets": ["new.1"], "refs": [{"id": source, "quote": quote}]}]}


def review(**fields):
    return reply({"decisions": [{"id": "C1", "verdict": "SUPPORTED"}],
                  "coverage": [{"target": "Q1", "state": "answered", "by": ["C1"]}],
                  "issues": [], **fields})


def neutral(prompt):
    return reply(tool="ask_user", args={"targets": ["new.1"], "field": "page",
                                       "new_questions": [question(prompt)]})


class ConsentTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.clock = FakeClock()

    def setup_wire(self, *steps):
        self.wire = ScriptedTransport(*steps)
        self.service = Service(self.path, v25=True, client_factory=self.wire.client_factory, clock=self.clock)
        self.session = self.service.new()

    def preview(self, message, **changes):
        return self.service.preview({**session_data(self.session), "message": message, **changes})

    def send(self, preview):
        job = self.service.start(start_data(preview))["job_id"]
        self.session = wait_for(self.service.jobs, job)["result"]
        return self.session["turns"][-1]["result"]

    def test_single_use_bound_preview_and_no_web_before_consent(self):
        self.setup_wire(neutral("条款"))
        with self.assertRaises(ValueError):
            self.preview("条款", scope={"web": True})
        with self.assertRaises(ValueError):
            self.preview("条款", history_selection=[True])
        p = self.preview("条款")
        with self.assertRaises(ValueError):
            self.service.start(start_data(p, consent=False))
        p = self.preview("条款")
        with self.assertRaises(ValueError):
            self.service.start(start_data(p, history_selection=[1]))
        p = self.preview("条款")
        self.clock.advance(300)
        with self.assertRaises(HistoryError):
            self.service.start(start_data(p))
        p = self.preview("条款")
        self.assertEqual(self.wire.sent, [])
        self.send(p)
        with self.assertRaises(HistoryError):
            self.service.start(start_data(p))
        self.assertEqual(len(self.wire.sent), 1)
        self.assertFalse(self.service.history.path.exists())

    def test_only_old_turn_selected_neither_revives_value_nor_leaks_correction(self):
        audit = review(coverage=[{"target": "Q1", "state": "open", "by": []},
                                 {"target": "Q2", "state": "answered", "by": ["C1"]}])
        follow_up = reply(tool="ask_user", args={"field": "page", "targets": ["Q1"]})
        self.setup_wire(neutral("总费用"), follow_up, reply(proposal("核实", "权益保留", "E3")), audit)
        self.send(self.preview("总费用", attachments=[text_file("月费25元，权益保留")]))
        edit = {"old": "25元", "new": "30元", "basis": "DO-NOT-FORWARD"}
        self.send(self.preview("更正", mode="correction", history_selection=[1], correction=edit))
        selected = self.preview("再核实", history_selection=[1])
        self.assertTrue(selected["notices"])
        self.assertIn("权益保留", str(selected["history"]))
        self.assertNotIn("25元", str(selected["history"]))
        self.assertNotIn("30元", str(selected))
        result = self.send(selected)
        self.assertEqual(result["claims"][0]["evidence"][0]["offset"], 6)
        self.assertEqual(len(self.wire.sent), 4)
        for req in self.wire.sent[2:]:
            body = json.dumps(req["messages"][-1], ensure_ascii=False)
            for secret in ("25元", "30元", "DO-NOT-FORWARD", "unselected-name"):
                self.assertNotIn(secret, body)
        self.assertIn("30元", str(self.preview("继续", history_selection=[2])["history"]))
        self.assertEqual(self.session["turns"][0]["materials"][0]["content"], "月费25元，权益保留")

    def test_ambiguous_and_stale_edits_cannot_replace_two_equal_prices(self):
        self.setup_wire(neutral("费用"))
        self.send(self.preview("费用", attachments=[text_file("月费25元，开通费25元")]))
        edit = {"old": "25元", "new": "30元", "basis": "只改开通费"}
        for fields in ({}, {"version": 2, "offset": 9}, {"offset": 0}):
            with self.assertRaises(ValueError):
                self.preview("更正", mode="correction", history_selection=[1], correction={**edit, **fields})
        p = self.preview("更正", mode="correction", history_selection=[1], correction={**edit, "offset": 9})
        self.assertEqual(p["history"][0]["materials"][0]["content"], "月费25元，开通费███")
        self.assertEqual(len(self.wire.sent), 1)

    def test_selection_is_opt_in_and_cannot_cross_task(self):
        self.setup_wire(neutral("问甲"), neutral("问乙"))
        self.send(self.preview("问甲", scope={"channel": "应用商店"}))
        self.assertFalse(self.preview("继续")["history"])
        for fields in ({"history_selection": [1], "include_history": False},
                       {"history_selection": [1, 1]}, {"history_selection": [2]},
                       {"history_selection": [1], "mode": "switch"},
                       {"history_selection": [1], "scope": {"channel": "官网"}}):
            with self.assertRaises(ValueError):
                self.preview("继续", **fields)
        self.send(self.preview("问乙", mode="switch"))
        self.assertNotEqual(*[t["task_id"] for t in self.session["turns"]])
        self.assertEqual([r["number"] for r in self.preview("继续", include_history=True)["history"]], [2])

    def test_invalid_quote_only_blocks_affected_question(self):
        data = proposal("本期", "本期可用")
        data["new_questions"].append(question("收藏"))
        data["targets"].append("new.2")
        data["claims"].append({"targets": ["new.2"], "text": "收藏永久保留",
                               "refs": [{"id": "E2", "quote": "永久"}]})
        self.setup_wire(reply(data), review())
        r = self.send(self.preview("本期和收藏", attachments=[text_file("本期可用")]))
        self.assertEqual([q["state"] for q in r["questions"]], ["answered", "unverified"])
        self.assertEqual(r["answer"], "本期可用")
        self.assertIn("invalid_quote", r["diagnostics"])
        self.assertNotIn("收藏永久保留", str(self.wire.sent[-1]))

    def test_bad_batch_does_not_commit_anchors_or_execute_read(self):
        data = proposal("权益", "仍可用")
        batch = reply(tool="read_evidence", args={"new_questions": data["new_questions"],
                                                  "targets": ["new.1"], "id": "E2"})
        invalid = reply(tool="read_evidence", number=2, args={"id": "E90"})
        batch["choices"][0]["message"]["tool_calls"].extend(invalid["choices"][0]["message"]["tool_calls"])
        self.setup_wire(batch, reply(data), review())
        r = self.send(self.preview("权益", attachments=[text_file("仍可用")]))
        self.assertEqual(r["status"], "complete")
        self.assertIn("denied_stale_reference", r["diagnostics"])
        self.assertEqual(r["actions"], [])
        self.assertEqual(len(r["questions"]), 1)
        self.assertEqual(len(self.wire.sent), 3)
        self.assertNotIn("tool_calls", str(self.wire.sent[-1]))

    def test_only_reviewed_change_can_invalidate_choice(self):
        first = proposal("使用多久", "八个月", "E1")
        first["fact_changes"] = [{"op": "add", "role": "choice", "subject": "本人", "attribute": "期间",
                                  "value": "八个月", "refs": [{"id": "E1", "quote": "八个月"}]}]
        follow = {"targets": ["Q1"], "claims": [], "gaps": [
            {"targets": ["Q1"], "field": "duration", "need": "确定期间"}],
            "fact_changes": [{"op": "suspend", "fact": "F1", "refs": [{"id": "E1", "quote": "未定"}]}]}
        confirmed = review(confirmed_changes=[1], decisions=[{"id": "G1", "verdict": "SUPPORTED"}],
                           coverage=[{"target": "Q1", "by": ["G1"], "state": "waiting"}])
        self.setup_wire(reply(first), review(confirmed_changes=[1]), reply(follow), TimeoutError(),
                        reply(follow), confirmed)
        self.send(self.preview("使用多久，八个月"))
        follow_up = self.preview("未定", history_selection=[1])
        self.assertEqual(follow_up["facts"][0]["value"], "八个月")
        self.assertEqual(self.send(follow_up)["review_status"], "failed")
        retry = self.preview("未定", history_selection=[1])
        self.assertEqual(retry["facts"][0]["value"], "八个月")
        self.send(retry)
        after = self.preview("继续", history_selection=[1])
        self.assertFalse(after["facts"])
        self.assertNotIn("八个月", str(after))

    def test_fact_metadata_cannot_smuggle_a_previous_unselected_identifier(self):
        prompt = proposal("新条件", "权益保留")
        prompt["fact_changes"] = [{"op": "add", "subject": "ONLY-IN-FIRST-TURN", "attribute": "权益",
                                  "value": "保留", "role": "policy", "refs": [{"id": "E2", "quote": "权益保留"}]}]
        self.setup_wire(neutral("初始"), reply(prompt), neutral("继续"))
        self.send(self.preview("初始", attachments=[text_file("ONLY-IN-FIRST-TURN")]))
        r = self.send(self.preview("新条件", history_selection=[1], attachments=[text_file("权益保留")]))
        self.assertIn("missing_binding", r["diagnostics"])
        self.send(self.preview("继续", history_selection=[2]))
        self.assertNotIn("ONLY-IN-FIRST-TURN", str(self.wire.sent[-1]))

    def test_same_subscription_alone_is_not_proof_of_recency(self):
        for later in (False, True):
            with self.subTest(later=later):
                original = proposal("状态", "开启")
                change = {"op": "add", "role": "observation", "subject": "账户", "attribute": "续订",
                          "value": "开启", "refs": [{"id": "E2", "quote": "开启"}]}
                original["fact_changes"] = [change]
                update = {"targets": ["Q1"], "claims": [{"targets": ["Q1"], "text": "页面显示关闭",
                          "refs": [{"id": "E2", "quote": "关闭"}]}], "gaps": [], "fact_changes": [
                              {**change, "op": "replace", "fact": "F1", "value": "关闭",
                               "refs": [{"id": "E2", "quote": "关闭"}]}]}
                self.setup_wire(reply(original), review(confirmed_changes=[1]),
                                reply(update), review(confirmed_changes=[1]))
                self.send(self.preview("状态", attachments=[text_file("开启")]))
                self.send(self.preview("核实", mode="after", history_selection=[1], same_subscription=True,
                                       later_observation=later, attachments=[text_file("关闭")]))
                view = self.preview("继续", history_selection=[1, 2])
                if later:
                    self.assertEqual([r["value"] for r in view["facts"]], ["关闭"])
                    self.assertNotIn("开启", str(view["history"]))
                else:
                    self.assertFalse(view["facts"])
                    self.assertIn("开启", str(view["history"]))
                    self.assertIn("关闭", str(view["history"]))
                    self.assertIn("矛盾", str(view["notices"]))

    def test_image_is_identical_on_both_calls_and_after_restart(self):
        item = proposal("合同", "仍须付款")
        item["claims"][0]["refs"][0]["region"] = "页尾"
        self.setup_wire(reply(item), review())
        p = self.preview("合同", attachments=[attachment("images/01-active.png", page=2)])
        png = p["materials"][0]["content"]
        self.send(p)
        for request in self.wire.sent:
            self.assertEqual(request["messages"][-1]["content"][-1]["image_url"]["url"], png)
            self.assertNotIn("ORIGINAL-NAME", str(request))
        saved = self.service.save(session_data(self.session))
        normal = Service(self.path)
        self.assertTrue(normal.read(saved["id"])["legacy"])
        with self.assertRaises(HistoryError):
            normal.preview({**session_data(saved), "message": "越版本续写"})
        live = Service(self.path, v25=True, client_factory=self.wire.client_factory)
        restored = live.read(saved["id"])
        self.assertEqual(restored, saved)
        self.assertEqual(restored["turns"][0]["materials"][0]["content"], png)
        live.end(session_data(restored), delete=True)
        with self.assertRaises(HistoryError):
            live.read(saved["id"])

    def test_limit_and_failed_snapshot_do_not_advance_memory(self):
        self.setup_wire(neutral("边界"), neutral("提交"))
        with patch("storage.service.MAX_SESSION_BYTES", 6):
            with self.assertRaises(HistoryError):
                self.preview("边界X")
            self.send(self.preview("边界"))
            with self.assertRaises(HistoryError):
                self.preview("X")
        saved = self.service.save(session_data(self.session))
        self.session = saved
        p = self.preview("提交")
        with patch.object(self.service.history, "write_snapshot", side_effect=OSError):
            token = self.service.start(start_data(p))["job_id"]
            wait_for(self.service.jobs, token, "error")
        self.assertEqual(saved, self.service.read(saved["id"]))
        self.assertEqual(saved, Service(self.path, v25=True, client_factory=self.wire.client_factory).read(saved["id"]))

    def test_cancel_delete_and_expiry_at_draft_and_review_cannot_resurrect(self):
        for action in ("cancel", "delete", "expire"):
            for blocked in (1, 2):
                with self.subTest(action=action, blocked=blocked):
                    self.setup_wire(reply(proposal("合同", "保留")), review())
                    entered, release = self.wire.hold(blocked)
                    p = self.preview("合同", attachments=[text_file("保留")])
                    token = self.service.start(start_data(p))["job_id"]
                    try:
                        self.assertTrue(entered.wait(3))
                        if action == "cancel":
                            self.service.jobs.cancel(token)
                        elif action == "delete":
                            self.service.end(session_data(self.session), delete=True)
                        else:
                            self.clock.advance(SESSION_TTL)
                            self.service.reap()
                    finally:
                        release.set()
                    deadline = monotonic()+3
                    while self.service.jobs.active and monotonic() < deadline:
                        sleep(.005)
                    self.assertEqual(self.service.jobs.active, 0)
                    self.assertEqual(len(self.wire.sent), blocked)
                    self.assertFalse(self.service.history.path.exists())
                    if action == "cancel":
                        self.assertEqual(self.service.read(self.session["id"])["turns"], [])
                    else:
                        with self.assertRaises(HistoryError):
                            self.service.read(self.session["id"])
