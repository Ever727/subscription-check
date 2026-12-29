"""Offline coverage for draft-local subtotals and their review provenance."""
import json
import unittest

from agent.v3.calculations import render
from tests import test_v3_runtime as harness
from tests.test_v3_runtime import REVISE, YES, doc, packet, preview


FEE = "三个月小计 {{calc:fee=3*14}} 元。〔U1〕〔E1〕"
TOTAL = "加建档费后合计 {{calc:@fee+9}} 元。〔U1〕〔E1〕"
REPEAT = "月费小计 {{calc:@fee}} 元。〔U1〕〔E1〕"


class ReuseTests(unittest.TestCase):
    def run_turn(self, *answers):
        f = harness.TurnTests()
        request = "计划使用三个月"
        result = f.execute(*answers, draft=preview(message=request, documents=[
            doc("U1", request, "user"), doc("E1", "月费14元，另收一次建档费9元。")]))
        self.packets = [packet(call) for call in f.wire.calls]
        return result

    def test_plain_repeat_and_expanded_formula_reach_review_without_new_calls(self):
        result = self.run_turn(FEE + TOTAL + REPEAT, YES)
        self.assertEqual(result["usage"]["calls"], 2)
        self.assertIn("(3 × 14) + 9 = 51 元", result["answer"])
        self.assertIn("月费小计 42 元", result["answer"])
        self.assertEqual(result["calculations"], [
            {"expression": "3*14", "value": "42.00"},
            {"expression": "(3*14)+9", "value": "51.00"}])
        review = self.packets[-1]
        self.assertEqual(review["candidate"], result["answer"])
        self.assertEqual(review["calculations"], [
            dict(c, arithmetic_verified=True) for c in result["calculations"]])
        self.assertNotIn("calculation_layout", review)
        self.assertNotIn("calculation_layout", result)
        self.assertNotIn("@fee", str(result))

    def test_review_can_correct_a_true_equation_with_the_wrong_savings_direction(self):
        # A verified equation cannot certify the meaning of the sentence around it.
        request = "使用八个月，选哪个？差多少？"
        terms = "按月45元，年付460元可抵100元并另付15元。"
        draft = preview(message=request, documents=[
            doc("U1", request, "user"), doc("E1", terms)])
        negative = "按月少花 {{calc:8*45-(460-100+15)}} 元。〔U1〕〔E1〕"
        positive = "按月少花 {{calc:(460-100+15)-8*45}} 元。〔U1〕〔E1〕"
        correction = json.dumps({"decision": "revise", "issues": [{
            "kind": "error", "problem": "节省额方向相反", "suggestion": "从较高的总额中减去较低的总额。"}]})
        turn = harness.TurnTests()
        result = turn.execute(negative, correction, positive, YES, draft=draft)
        _, review, repair, recheck = [packet(call) for call in turn.wire.calls]
        self.assertIn("= -15", review["candidate"])
        self.assertTrue(review["calculations"][0]["arithmetic_verified"])
        self.assertIn("节省额方向相反", str(repair["issues"]))
        self.assertEqual(recheck["candidate"], result["answer"])
        self.assertEqual(result["calculations"][0]["value"], "15.00")
        self.assertNotIn("= -15", result["answer"])

    def test_layout_distinguishes_handwritten_and_equal_but_distinct_subtotals(self):
        text = '手写 42 元 {"index":1}。{{calc:fee=3*14}} 元，{{calc:@fee}} 元，'
        bound = render(text + "{{calc:6*7}} 元，{{calc:3 * 14}} 元。")
        self.assertFalse(bound.issues)
        self.assertEqual([c["expression"] for c in bound.calculations()], ["3*14", "6*7"])
        layout = bound.repair_fields()["calculation_layout"]
        self.assertEqual(layout[0], '手写 42 元 {"index":1}。')
        self.assertEqual([p["index"] for p in layout if isinstance(p, dict)], [1, 1, 2, 1])
        self.assertEqual((layout[1]["input"], layout[3]["input"]), ("fee=3*14", "@fee"))
        self.assertNotIn("calculation_layout", render("仅手写 42 元。").repair_fields())

    def test_references_keep_grouping_across_nested_subtraction_and_multiplication(self):
        bound = render("结转 {{calc:left=20-4*3}} 元，可用 {{calc:credit=20+@left}} 元，"
                       "合计 {{calc:2*12+13*3-@credit}} 元。")
        self.assertFalse(bound.issues)
        self.assertEqual(bound.calculations()[-1],
                         {"expression": "2*12+13*3-(20+(20-4*3))", "value": "35.00"})

    def test_invalid_or_forward_references_are_never_resolved_from_elsewhere(self):
        for text in (REPEAT, REPEAT + FEE, FEE + FEE, "{{calc:x=@x+3}}", "{{calc:x=1/0}}" + REPEAT,
                     FEE + "{{calc:@fee2}}", FEE + "{{calc:2@fee}}", "{{calc:3x=1+2}}",
                     FEE + "{{calc:@fee}}0 元", FEE + "3{{calc:@fee}} 元"):
            with self.subTest(text=text):
                self.assertTrue(render(text).issues)

    def test_expansion_cannot_bypass_arithmetic_limits(self):
        chain = ["{{calc:a0=1+1}}"]
        for i in range(1, 8):
            chain.append("{{calc:a%d=@a%d+@a%d}}" % (i, i - 1, i - 1))
        self.assertFalse(render("。".join(chain[:4])).issues)
        self.assertTrue(render("。".join(chain)).issues)

    def test_repair_is_a_new_scope_even_if_the_previous_layout_is_visible(self):
        result = self.run_turn(FEE, REVISE, TOTAL, YES)
        _, review, repair, recheck = self.packets
        self.assertNotIn("calculation_layout", review)
        self.assertEqual(repair["calculation_layout"][1]["input"], "fee=3*14")
        self.assertNotIn("calculation_layout", recheck)
        self.assertTrue(recheck["calculation_issues"])
        self.assertEqual(result["outcome"], "unavailable")
        result = self.run_turn(FEE.replace("3*14", "3*15"), REVISE, FEE + TOTAL, YES)
        self.assertIn("= 51 元", result["answer"])
        self.assertNotIn("calculation_layout", self.packets[-1])
        self.assertEqual(self.packets[-1]["calculations"][1]["expression"], "(3*14)+9")

    def test_no_partial_approval_even_if_repeat_includes_definition(self):
        draft = FEE + "\n\n" + REPEAT + "\n\n" + TOTAL
        for include_definition in (False, True):
            excerpt = render((FEE + "\n\n" if include_definition else "") + REPEAT).text
            verdict = json.dumps({"decision": "approve_excerpt", "excerpt": excerpt})
            result = self.run_turn(FEE, REVISE, draft, verdict)
            self.assertEqual(result["outcome"], "unavailable")
            self.assertNotIn("calculations", result)
            self.assertNotIn(excerpt, result["answer"])
