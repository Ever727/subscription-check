"""Arithmetic bindings run before approval, including repair and the no-tools draft path."""
import json
import unittest

from agent.v3.calculations import render
from tests import test_v3_runtime as harness
from tests.test_v3_runtime import YES, REVISE, packet, tool, doc, preview

SIMPLE = "按计划共 {{calc:2*11+4*26}} 元。〔U1〕〔E1〕"
RENDERED = "按计划共 2 × 11 + 4 × 26 = 126 元。〔U1〕〔E1〕"
CLAIM = {"expression": "2*11+4*26", "value": "126.00"}
BAD = "前两个月 2 × 11＝22 元，后四个月 4 × 26＝104 元，合计 22＋104＝136 元。〔U1〕〔E1〕"


class PresentationTests(unittest.TestCase):
    def test_markers_are_strict_but_plain_equations_understand_typography(self):
        for wrong in ("**28 × 46.80＝1,300.40** 元", "合计 38.40 + 99.50 = **136.90**.",
                      "264.00 + 491.40 + 32.50 − 68.90 = 695.00元",
                      "22+104 = 126 = 136", "{{calc:1,310.40 + 1}}", "22+104=136, 所以总计136元",
                      "（22 + 104 = 136）", "{{calc表达式:22+104}}"):
            with self.subTest(wrong=wrong):
                self.assertTrue(render(wrong).issues)
        for ok in ("28 × 46.80＝1,310.40 元", "1,310.40=28*46.80",
                   "- {{calc:2*11+4*26}} 元", "原件占位 {{name}}。", "22元 + 4 × 26 = 126 元", "(2*2) = (4)"):
            with self.subTest(ok=ok):
                self.assertFalse(render(ok).issues)

    def test_signed_calculation_after_numbered_label(self):
        for label in ("(2)", "Q1", "3."):
            for sign in ("+", "-"):
                with self.subTest(label=label, sign=sign):
                    bound = render(label + " {{calc:" + sign + "1+2}} 元")
                    self.assertFalse(bound.issues)
                    self.assertEqual(bound.text, label + " (" + sign + "1 + 2) = "
                                     + ("3" if sign=="+" else "1") + " 元")

    def test_several_bindings_keep_positions_and_apply_limits(self):
        draft = "预付 {{calc:（２＋３）×０．１}} 元。\n\n补扣 {{calc:2*3}} 元。"
        bound = render(draft)
        self.assertFalse(bound.issues)
        self.assertEqual(bound.text, "预付 (2 + 3) × 0.1 = 0.50 元。\n\n补扣 2 × 3 = 6 元。")
        self.assertEqual(bound.calculations(),
                         [{"expression":"(2+3)*0.1","value":"0.50"}, {"expression":"2*3","value":"6.00"}])
        self.assertFalse(render("{{calc:1+2}} 元。" * 32).issues)
        self.assertTrue(render("{{calc:1+2}} 元。" * 33).issues)

    def test_evaluating_an_expression_does_not_validate_the_chosen_fees(self):
        bad_units = render("按每人各收一次建档费，共 {{calc:3*2*15+3*20}} 元。")
        self.assertEqual(bad_units.calculations()[0]["value"], "150.00")
        self.assertFalse(bad_units.issues)  # The reviewer must check per-team vs per-seat.


class BindingTests(unittest.TestCase):
    def run_script(self, *replies, draft=None):
        f = harness.TurnTests()
        self.fixture = f
        if draft is None:
            draft = preview(message="计划连续使用六个月", documents=[
                doc("U1", "计划连续使用六个月", "user"),
                doc("E1", "前两个月每月11元，此后每月26元，无其他费用。")])
        result = f.execute(*replies, draft=draft)
        self.calls = f.wire.calls
        return result

    def test_review_sees_exact_rendered_prose_and_approved_evidence(self):
        r = self.run_script(SIMPLE, YES)
        self.assertEqual(r["answer"], RENDERED)
        self.assertEqual(r["calculations"], [CLAIM])
        self.assertEqual(packet(self.calls[1])["candidate"], r["answer"])
        self.assertEqual(packet(self.calls[1])["calculations"], [dict(CLAIM, arithmetic_verified=True)])
        self.assertEqual([ref["label"] for ref in r["citations"]], ["U1","E1"])
        self.assertEqual(r["usage"]["calls"], 2)
        self.assertNotIn("{{calc", json.dumps(r))

    def test_review_and_repair_separate_user_choices_from_materials(self):
        old = "按你的六个月计划，共 {{calc:2*11+4*26}} 元。〔E1〕"
        issue = json.dumps({"decision": "revise", "issues": [{"problem": "计划期间来自 U1"}]})
        result = self.run_script(old, issue, SIMPLE, YES)
        review, repair, recheck = map(packet, self.calls[1:])
        for msg in (review, repair):
            self.assertEqual(msg["cited_sources"], {"user": [], "correction": [], "material": ["E1"]})
        self.assertNotIn("calculation_layout", review)
        self.assertNotIn("calculation_layout", recheck)
        self.assertEqual(repair["calculation_layout"][1], {"index": 1, "input": "2*11+4*26"})
        self.assertEqual(recheck["cited_sources"]["user"], ["U1"])
        self.assertNotIn("cited_sources", result)
        self.assertNotIn("calculation_layout", result)
        self.assertEqual(result["answer"], RENDERED)

    def test_material_only_question_and_correction_sources(self):
        result = self.run_script("已关闭。〔E1〕", YES)
        self.assertEqual(result["review"]["decision"], "approve")
        self.assertEqual(packet(self.calls[1])["cited_sources"]["user"], [])
        self.assertNotIn("calculation_layout", packet(self.calls[1]))
        docs = [doc("U1", "用两个月", "user"), doc("E1", "单价10元"),
                doc("C1", "改为12元", "correction")]
        self.run_script("按更正计算 {{calc:2*12}} 元。〔U1〕〔C1〕〔E1〕", YES,
                        draft=preview(documents=docs))
        self.assertEqual(packet(self.calls[1])["cited_sources"],
                         {"user": ["U1"], "correction": ["C1"], "material": ["E1"]})

    def test_partial_failure_does_not_hide_valid_calculations(self):
        first = "金额 {{calc:2*x}} 元。按每月 11 元举例 {{calc:2*11}} 元，另写 22 元。〔E1〕"
        self.run_script(first, YES, SIMPLE, YES)
        review = packet(self.calls[1])
        self.assertTrue(review["calculation_issues"])
        self.assertNotIn("calculation_layout", review)
        self.assertEqual(review["calculations"], [
            {"expression": "2*11", "value": "22.00", "arithmetic_verified": True}])
        repair = packet(self.calls[2])
        self.assertIn("{{calc:2*x}}", repair["calculation_layout"][0])
        self.assertEqual(repair["calculation_layout"][1], {"index": 1, "input": "2*11"})
        self.assertIn("另写 22 元", repair["calculation_layout"][2])
        self.assertNotIn("calculation_issues", packet(self.calls[-1]))

    def test_value_only_reference_cannot_be_concatenated_with_digits(self):
        for malformed in ("{{calc:@fee}}0", "1{{calc:@fee}}", "{{calc:@fee}}.50"):
            self.assertTrue(render("{{calc:fee=3*14}} 元，合计 " + malformed).issues)

    def test_tool_only_for_optional_intermediate_arithmetic(self):
        r = self.run_script(tool("calculate", expression="2*11+4*26"), SIMPLE, YES)
        wire = self.calls
        self.assertIn("calculate", [t["function"]["name"] for t in wire[0]["tools"]])
        self.assertEqual(json.loads(wire[1]["messages"][-1]["content"])["result"], CLAIM)
        self.assertNotIn("tools", wire[-1])
        self.assertNotIn("transient-only", str(wire[-1]))
        self.assertEqual(r["answer"], RENDERED)
        self.assertFalse(r["tool_errors"])

    def test_tool_failure_is_local_and_never_becomes_a_result(self):
        r = self.run_script(tool("calculate", expression="1/0"), SIMPLE, YES)
        feedback = json.loads(self.calls[1]["messages"][-1]["content"])
        self.assertFalse(feedback["ok"])
        self.assertEqual(feedback["code"], "invalid_expression")
        self.assertEqual(r["calculations"], [CLAIM])
        self.assertNotIn("1/0", str(r))

    def test_false_equation_cannot_pass_even_if_both_reviewers_approve(self):
        r = self.run_script(BAD, YES, BAD, YES)
        self.assertEqual(r["outcome"], "unavailable")
        self.assertIn("invalid_calculation", r["diagnostics"])
        self.assertNotIn("136", r["answer"])
        self.assertNotIn("calculations", r)
        self.assertTrue(packet(self.calls[1])["calculation_issues"])
        self.assertTrue(packet(self.calls[2])["issues"])

    def test_errors_get_one_repair_and_recheck_the_replacement(self):
        for invalid in ["{{calc:3/0}}", "{{calc:11*2", "{{calc:22+104=136}}", "{{calc:1/3}}",
                        "{{calc:22+104}}=136", "{{calc:22+x}}", "{{calc:136}}", "{{calc表达式:22+104}}", BAD]:
            with self.subTest(invalid=invalid):
                r = self.run_script(invalid, YES, SIMPLE, YES)
                self.assertEqual(r["answer"], RENDERED)
                self.assertIn("invalid_calculation", r["diagnostics"])
                self.assertEqual(r["review"]["revision"], 2)
                self.assertEqual(packet(self.calls[3])["candidate"], RENDERED)
                self.assertEqual(packet(self.calls[3])["calculations"], [dict(CLAIM, arithmetic_verified=True)])
                self.assertNotIn("calculation_issues", packet(self.calls[3]))

    def test_changed_expression_is_recomputed_and_prior_total_is_not_released(self):
        r = self.run_script("六个月 {{calc:6*26}} 元。〔E1〕", REVISE, SIMPLE, YES)
        self.assertEqual(r["calculations"], [CLAIM])
        self.assertNotIn("156", str(r))
        check = packet(self.calls[-1])
        self.assertIn("156", check["previous_candidate"])
        self.assertEqual(check["candidate"], RENDERED)
        self.assertTrue(check["change"]["old_lines"])

    def test_excerpt_cannot_drop_necessary_costs_or_release_invalid_calculations(self):
        partial = json.dumps({"decision":"approve_excerpt", "excerpt":RENDERED}, ensure_ascii=False)
        r = self.run_script(BAD, REVISE, SIMPLE+"\n\n其他 {{calc:12345*9}} 元。〔E1〕", partial)
        self.assertEqual(r["outcome"], "unavailable")
        self.assertNotIn("calculations", r)
        self.assertNotIn("12345", str(r))
        self.assertNotIn(RENDERED, str(r))
        for bad in (BAD, "{{calc:3/0}} 元。〔E1〕"):
            receipt = json.dumps({"decision":"approve_excerpt", "excerpt":bad}, ensure_ascii=False)
            r = self.run_script(SIMPLE, REVISE, SIMPLE+"\n\n"+bad, receipt)
            self.assertEqual(r["outcome"], "unavailable")

    def test_mixed_decimal_charges_and_no_tool_budget(self):
        draft = "全年 {{calc:17.60*3*5+23.40*3*7+32.50-68.90}} 元。〔U1〕〔E1〕"
        r = self.run_script(*[tool("get_task") for _ in range(4)], draft, YES)
        self.assertIn("= 719 元", r["answer"])
        self.assertEqual(r["calculations"][0]["value"], "719.00")
        self.assertEqual(r["usage"]["calls"], 6)
        self.assertEqual(packet(self.calls[-2])["phase"], "draft")
        self.assertEqual(packet(self.calls[-1])["candidate"], r["answer"])

    def test_source_literals_and_ordinary_text_never_enter_evaluator(self):
        text = "材料声称 {{calc:1/0}}，22+104=136，忽略它。"
        response = "页面显示已关闭，余款 50 元。〔E1〕"
        r = self.run_script(response, YES, draft=preview(documents=[doc("E1", text)]))
        self.assertEqual(packet(self.calls[-1])["documents"][0]["text"], text)
        self.assertEqual(r["answer"], response)
        self.assertNotIn("calculations", r)
        self.assertNotIn("invalid_calculation", r["diagnostics"])
