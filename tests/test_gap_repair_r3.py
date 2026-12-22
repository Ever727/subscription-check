"""Offline controls for a one-slot, independently reviewed question edit."""
from copy import deepcopy
import unittest

from agent.demo import reply
from agent.release_r2 import publish
from agent.repair_r2 import apply, merge, offer
from tests.test_r3_boundaries import ASK, RULE, SCOPED, ReviewFixture, decision, receipt
from tests.test_repair_r2 import accepted, setup


OLD = "请补充管理员和普通成员的导出规则。"
NEW = "请补充普通成员的导出规则。"


def revision(**overrides):
    return dict(action="gap", issue_id="I1", base_revision=1,
                gap={"field": "terms", "text": NEW, **overrides})


class GapRepair(ReviewFixture, unittest.TestCase):
    def setUp(self):
        self.ledger, self.frozen, _ = setup()
        self.frozen["claims"].pop()
        self.frozen["gaps"] = [dict(id="G1", field="terms", targets=["Q1"], text=OLD),
                               dict(id="G2", field="price", targets=["Q1"], text="请补充适用价格。")]
        review = accepted(self.frozen)
        review["decisions"] = [d for d in review["decisions"] if d["id"] != "G1"]
        review["issues"] = [dict(code="wrong_applicability", affected=["G1"], sources=[], next="repair")]
        self.first = publish(**self.frozen, review=review)

    def permit(self):
        return offer(self.frozen, self.first, edit_gaps=True)

    def test_only_rejected_slot_is_editable_and_precedes_local_omission(self):
        self.assertIsNone(offer(self.frozen, self.first))
        issue = self.first["issues"][0]
        for change in ({"affected": ["G2"]}, {"targets": ["Q2"]}, {"affected": ["G1", "G2"]}):
            first = dict(self.first, issues=[{**issue, **change}])
            self.assertIsNone(offer(self.frozen, first, edit_gaps=True))
        self.first["issues"].insert(0, dict(issue, id="I2", code="missing_binding",
                                            affected=["Q1"], sources=["E2"]))
        permit = self.permit()
        self.assertEqual((permit["gap_id"], permit["field"]), ("G1", "terms"))
        self.assertEqual(permit["allowed"], ["gap", "decline"])

    def test_only_text_changes_and_every_attempt_consumes_its_permit(self):
        for change in ({"field": "price"}, {"id": "G2"}, {"targets": ["Q2"]}, {"text": " " + OLD}):
            permit = self.permit()
            with self.subTest(change=change), self.assertRaises(ValueError):
                apply(self.frozen, permit, revision(**change), self.ledger)
            with self.assertRaises(ValueError):
                apply(self.frozen, permit, revision(), self.ledger)
        permit = self.permit()
        batch = apply(self.frozen, permit, revision(), self.ledger)
        expected = deepcopy(self.frozen)
        expected["gaps"][0]["text"] = NEW
        self.assertEqual(batch, expected)
        second = publish(**batch, review=accepted(batch))
        self.assertIs(merge(self.first, second, permit), second)
        second["gap_items"][0]["field"] = "price"
        self.assertIs(merge(self.first, second, permit), self.first)

    def test_only_successful_recheck_releases_new_question(self):
        draft = reply({"answers": [{"question": {"intent": "导出", "anchors": [{"id": "E1", "quote": ASK}]},
                                    "claims": [{"text": SCOPED, "refs": [{"id": "E2", "quote": RULE}]}],
                                    "gaps": [{"field": "terms", "text": OLD}]}]})
        first = receipt(decision("C1"), decision("G1", "revise", reason="管理员规则已有。"))

        def edit(packet):
            self.assertEqual(packet["feedback"]["reason"], "管理员规则已有。")
            self.assertEqual(packet["gaps"][0]["text"], OLD)
            self.assertEqual(packet["issues"][0]["gap_id"], "G1")
            return revision()

        for status in ("supported", "reject", "timeout"):
            check = TimeoutError() if status == "timeout" else receipt(decision("C1"), decision("G1", status))
            with self.subTest(status=status):
                result = self.execute(draft, first, edit, check)
                self.assertEqual(result["claims"][0]["text"], SCOPED)
                self.assertNotIn(OLD, result["answer"])
                self.assertEqual(result["gaps"], [NEW] if status == "supported" else [])
                self.assertEqual(result["repair"]["recovered"], status == "supported")
