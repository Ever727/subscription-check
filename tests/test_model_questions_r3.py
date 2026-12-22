"""Review the actual model question, with no program-authored substitute."""
from copy import deepcopy
import unittest

from agent.demo import reply
from agent.runtime_r3 import R3Tools
from tests.acceptance import fixtures_r2
from tests.test_actions_r2 import parameters
from tests.test_r2_flow import PLAN, DRAFT, MESSAGE, MATERIAL
from tests.test_r3_boundaries import ASK, ReviewFixture, decision, pricing, receipt


PRICE = "能提供优惠结束后适用的每月单价吗？"
POLICY = "这份套餐只收月费。"


class ModelQuestions(ReviewFixture, unittest.TestCase):
    def cost(self, *steps, gaps=(), policy=False):
        spec = fixtures_r2.cases()["cost"][0]
        draft = parameters(fixtures_r2.draft("cost", 1, 2))
        group, = draft["answers"]
        group["gaps"] = [{"field": "price", "text": text} for text in gaps]
        if policy:
            group["claims"].append({"text": POLICY, "refs": [{"id": "E2", "quote": "本套餐仅收月费"}]})
        return self.execute(fixtures_r2.draft("cost", 1, 1), reply(draft), *steps,
                            message=spec["message"], material=spec["material"])

    def test_no_direct_template_tool_for_an_unanswered_question(self):
        from tests.test_actions_r2 import make_tools
        base = make_tools()
        tools = R3Tools(base.ledger, base.task.task, {"web": False}, lambda: None, None,
                        base.budget, None, lambda *args: None)
        names = {t["function"]["name"] for t in tools.definitions()}
        self.assertNotIn("ask_user", names)
        self.assertIn("submit_answer", names)

    def test_question_only_is_reviewed_and_never_replaced_on_rejection(self):
        text = "能否补充普通成员关闭续费后的导出条款？"
        group = {"question": {"intent": "导出", "anchors": [{"id": "E1", "quote": ASK}]},
                 "gaps": [{"field": "terms", "text": text}]}
        for status, expected in (("supported", [text]), ("reject", [])):
            with self.subTest(status=status):
                draft = reply(tool="submit_answer", args={"answers": [group]})
                result = self.execute(draft, receipt(decision("G1", status)), spare_calls=1)
                self.assertEqual(result["gaps"], expected)
                self.assertEqual(result["answer"], "".join(expected))

    def test_reviewer_can_request_a_missing_question_without_writing_it(self):
        rows = [decision(f"C{i}") for i in (1, 2, 3)]
        def missing(packet):
            self.assertEqual(packet["gaps"], [])
            return {**pricing(*rows)(packet),
                    "missing": [{"id": "Q1", "sources": ["E2"], "suggestion": "请追问续费单价"}]}

        def add_question(packet):
            self.assertEqual(packet["feedback"]["suggestion"], "请追问续费单价")
            return {"issue_id": packet["issues"][0]["issue_id"], "base_revision": 1,
                    "action": "gap", "gap": {"field": "price", "text": PRICE}}
        result = self.cost(missing, add_question, pricing(*rows, decision("G1")))
        self.assertEqual(result["gaps"], [PRICE])
        self.assertTrue(result["repair"]["recovered"])

    def test_review_gets_price_intervals_and_verbatim_model_text(self):
        def review(packet):
            self.assertEqual([g["text"] for g in packet["gaps"]], [PRICE])
            plan, = packet["plans"]
            self.assertIn("price", plan["gaps"])
            self.assertEqual(plan["missing_ranges"][0]["start"], 4)
            self.assertEqual(plan["missing_ranges"][0]["end"], 8)
            self.assertFalse(packet["local_issues"])
            self.assertEqual(packet["claims"][-1]["text"], POLICY)
            return pricing(*(decision(k) for k in ("C1", "C2", "C3", "C4", "G1")))(packet)

        result = self.cost(review, gaps=[PRICE], policy=True)
        self.assertEqual(result["gaps"], [PRICE])
        self.assertEqual(result["claims"][-1]["evidence"][0]["quote"], "本套餐仅收月费")
        self.assertTrue(result["review_complete"])
        self.assertEqual(result["status"], "partial")

    def test_omitted_or_missing_question_does_not_promote_subtotal_to_total(self):
        for draft in ([], [PRICE]):
            with self.subTest(draft=draft):
                ids = [decision(f"C{i}") for i in (1, 2, 3)]
                if draft:
                    ids.append(decision("G1", "omit"))
                result = self.cost(pricing(*ids), gaps=draft)
                self.assertFalse(result["gaps"])
                self.assertEqual(result["status"], "partial")
                self.assertIn("48", result["answer"])
                self.assertIn("gaps", [i.get("path") for i in result["issues"]])

    def test_same_field_is_not_silently_deduplicated(self):
        alternative = "请提供优惠期结束后的续费价格。"
        def review(packet):
            self.assertEqual([g["text"] for g in packet["gaps"]], [PRICE, alternative])
            return pricing(decision("C1"), decision("C2"), decision("C3"),
                           decision("G1", "omit"), decision("G2"))(packet)
        result = self.cost(review, gaps=[PRICE, alternative])
        self.assertEqual(result["gaps"], [alternative])

    def test_price_quote_alone_cannot_replace_an_arithmetic_dependency(self):
        draft = deepcopy(DRAFT)
        draft["answers"][0]["claims"].append({
            "text": "应付款为999元。", "refs": [{"id": "E2", "quote": "每月19元"}]})
        def review(packet):
            self.assertNotIn("999", str(packet["claims"]))
            return pricing(decision("C1"), decision("C2"), decision("C3"))(packet)
        result = self.execute(reply(tool="calculate_plan", args=PLAN), reply(draft), review,
                              message=MESSAGE, material=MATERIAL)
        self.assertIn("76", result["answer"])
        self.assertNotIn("999", result["answer"])

    def test_only_published_explanation_fulfils_an_explicit_request(self):
        result = self.execute(reply(tool="calculate_plan", args=PLAN), reply(DRAFT),
                              pricing(decision("C1"), decision("C2"), decision("C3", "omit")),
                              message=MESSAGE, material=MATERIAL)
        self.assertIn("76", result["answer"])
        self.assertEqual(result["status"], "partial")
        self.assertIn("explanation", [i.get("path") for i in result["issues"]])
