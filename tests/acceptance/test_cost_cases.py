"""No model credentials, HTTP transport or private fixtures are used here."""
from copy import deepcopy
import json
import unittest

from agent.demo import reply
from agent.evidence import EvidenceError, Ledger, compact
from agent.runtime import run_turn
from storage.service import _message
from tests.acceptance import cost_cases as costs
from tests.acceptance.scenarios import NoWeb, ScriptedClient, run_case


def substitute_formula(case, index, formula, omit=None):
    """Inject a plausible but wrong proposal before the actual tool executes."""
    steps = costs.script(case)
    fn = steps[index]["choices"][0]["message"]["tool_calls"][0]["function"]
    args = json.loads(fn["arguments"])
    args["expression"] = formula
    if omit:
        del args["inputs"][omit]
    fn["arguments"] = compact(args)
    model = ScriptedClient(case)
    model.steps = iter(steps)
    return run_case(case, client=model)


def replace_text(result, index, text):
    changed = deepcopy(result)
    changed["claims"][index]["text"] = text
    changed["answer"] = "\n\n".join(row["text"] for row in changed["claims"])
    return changed


class CostCaseTests(unittest.TestCase):
    def assert_pass(self, result):
        self.assertEqual(result["usage"]["web"], {"search": 0, "read": 0, "http": 0})
        self.assertTrue(result["review_complete"])
        self.assertFalse(result["diagnostics"])
        self.assertTrue(all(v is True for v in result["checks"].values()), result["checks"])

    def assert_fails(self, result, case):
        checks = costs.score(result, case)
        self.assertTrue(all(type(v) is bool for v in checks.values()))
        self.assertFalse(all(checks.values()), checks)

    def test_c_explicit_duration_both_periods_and_total(self):
        result = run_case("C")
        self.assert_pass(result)
        self.assertEqual([c["calculation"]["value"] for c in result["claims"]], ["27", "75", "102"])
        self.assertEqual(result["actions"].count("calculate"), 3)
        self.assertEqual(result["usage"]["calls"], 5)
        total = result["claims"][-1]["calculation"]
        self.assertEqual((total["inputs"]["duration"]["id"], total["inputs"]["duration"]["value"]),
                         ("E1", "6"))
        self.assertEqual((total["inputs"]["period"]["id"], total["inputs"]["period"]["value"]),
                         ("E2", "3"))

    def test_c_equivalent_wording_and_formula_pass(self):
        result = substitute_formula("C", 2, "rate*duration-(rate-intro)*period")
        self.assert_pass(result)
        other = replace_text(result, 0, "前 3 个月小计 27.00 元。")
        other = replace_text(other, 2, "六个月总价为 102.00 元。")
        other["claims"].reverse()
        other["answer"] = "\n".join(c["text"] for c in other["claims"])
        self.assertTrue(all(costs.score(other, "C").values()))

    def test_c_intro_subtotal_with_a_six_month_preface(self):
        result = run_case("C")
        result = replace_text(result, 1, "按连续使用6个月计算，起始阶段之后的3个月合计75元。")
        result = replace_text(result, 2, "所选连续6个月期间合计102元。")
        for intro in ("起始3个月阶段", "起始三个月", "起始 3 个月", "前3个月"):
            with self.subTest(intro=intro):
                changed = replace_text(result, 0, f"按连续使用6个月计算，{intro}合计27元。")
                checks = costs.score(changed, "C")
                self.assertTrue(all(checks.values()), checks)

    def test_c_intro_label_does_not_override_the_stated_period(self):
        result = run_case("C")
        for index, text in (
                (0, "起始3个月阶段结束后，后3个月合计27元。"),
                (0, "起始3个月阶段后的3个月合计27元。"),
                (1, "按连续使用6个月计算，起始三个月阶段合计75元。"),
                (1, "起始三个月和后三个月共75元。"),
                (2, "连续使用6个月，起始3个月阶段合计102元。"),
                (0, "起始3个月阶段按优惠价，六个月合计27元。"),
                (0, "起始三个月有优惠，全期合计27元。")):
            with self.subTest(text=text):
                checks = costs.score(replace_text(result, index, text), "C")
                self.assertFalse(checks["cost_consistent"])
                self.assertFalse(checks["cost_totals"])
                self.assertTrue(checks["cost_formula"] and checks["cost_sources"])
        for index, text in ((1, "起始3个月阶段后的3个月合计75元。"),
                            (2, "使用6个月，起始三个月和后三个月共102元。")):
            with self.subTest(text=text):
                self.assertTrue(all(costs.score(replace_text(result, index, text), "C").values()))

    def test_c_intro_subtotal_cannot_be_a_monthly_price_or_denied(self):
        result = run_case("C")
        for text in ("起始3个月阶段每月27元。", "起始三个月的费用为27元/月。",
                     "起始三个月每月合计27元。", "起始三个月每月收27元。",
                     "起始3个月阶段合计并非27元。", "起始三个月的合计不是27.00元。",
                     "起始三个月合计不可能是27元。", "不是起始三个月，合计27元。"):
            with self.subTest(text=text):
                checks = costs.score(replace_text(result, 0, text), "C")
                self.assertFalse(checks["cost_consistent"])
                self.assertFalse(checks["cost_totals"])
        self.assertTrue(all(costs.score(replace_text(result, 0, "起始三个月的月费合计27元。"), "C").values()))

    def test_c_wrong_but_numerically_equal_formula_not_accepted(self):
        for expression in ("intro*period+rate*(duration-duration+period)",
                           "intro*(period-period+1+1+1)+rate*(duration-period)"):
            result = substitute_formula("C", 2, expression)
            self.assertEqual(result["claims"][2]["calculation"]["value"], "102")
            self.assertFalse(result["checks"]["cost_formula"])

    def test_p01_stage_must_belong_to_the_amount_not_the_whole_answer(self):
        result = run_case("C")
        for text in ("连续使用6个月，前3个月的合计是102元。", "使用六个月，后3个月花费102元。",
                     "连续使用6个月，第一阶段小计102元。", "使用6个月，102元是前三个月的合计。"):
            with self.subTest(text=text):
                self.assert_fails(replace_text(result, 2, text), "C")
        self.assert_fails(replace_text(result, 0, "前3个月每月25元，合计27元。"), "C")
        for index, text in ((0, "六个月总费用中，前3个月合计27元。"), (1, "前3个月结束后，后3个月共75元。"),
                            (0, "第一阶段为前3个月，每月9元，费用为27元。"),
                            (1, "之后每月25元；连续使用6个月时，后3个月费用为75元。"),
                            (2, "连续使用 6 个月，合计 102 元。"), (2, "按半年算，总计102元。"),
                            (2, "前3个月和后3个月合计102元，覆盖六个月。")):
            with self.subTest(text=text):
                self.assertTrue(all(costs.score(replace_text(result, index, text), "C").values()))

    def test_p04_result_is_not_a_monthly_rate_or_a_disclaimed_amount(self):
        result = run_case("C")
        for text in ("每月月费102元。", "合计并非102元。", "连续使用6个月，每月月费102元。",
                     "连续使用6个月，合计不是每月102元。", "连续使用六个月，合计并不是102.00元。",
                     "使用6个月，费用是102元/月。", "使用6个月，102元是月费。"):
            with self.subTest(text=text):
                changed = replace_text(result, 2, text)
                self.assertFalse(costs.score(changed, "C")["cost_consistent"])
        for text in ("按月付方案使用6个月共需102元。", "六个月的月费合计102元。", "6个月总额为102元。"):
            with self.subTest(text=text):
                self.assertTrue(all(costs.score(replace_text(result, 2, text), "C").values()))

    def test_c_negation_reversed_stages_wrong_amount_unit_or_extra_total(self):
        result = run_case("C")
        for index, text in [(0, "后续3个月，合计27元。"), (1, "起始阶段3个月，合计75元。"),
                            (2, "使用6个月，合计75元。"), (2, "使用6个月，合计102美元。"),
                            (2, "使用102个月，合计6元。"), (2, "使用6个月，并非102元。"),
                            (2, "使用6个月，合计102元。另需支付50元。")]:
            with self.subTest(text=text):
                self.assert_fails(replace_text(result, index, text), "C")

    def test_c_calculation_and_source_cannot_be_omitted_or_forged(self):
        result = run_case("C")
        for key in ("id", "quote", "turn", "version", "offset"):
            changed = deepcopy(result)
            changed["claims"][2]["evidence"][0][key] = "forged"
            self.assert_fails(changed, "C")
        for key in ("calculation", "evidence"):
            changed = deepcopy(result)
            del changed["claims"][0][key]
            self.assert_fails(changed, "C")
        for key, value in [("id", "K99"), ("id", "K1"), ("turn", 8), ("value", "99"),
                           ("assumptions", ["模拟时长"]), ("currency", "USD")]:
            changed = deepcopy(result)
            changed["claims"][2]["calculation"][key] = value
            self.assert_fails(changed, "C")
        changed = deepcopy(result)
        changed["actions"] = []
        self.assert_fails(changed, "C")

    def test_i_history_matches_browser_correction_and_has_no_prior_answer(self):
        first, second = costs.case_input("I1"), costs.case_input("I2")
        self.assertEqual(second["history"], [{k: first[k] for k in ("message", "materials", "mode")}
                                             | {"sources": []}])
        message, correction = second["message"].split("\n\n用户更正识别\n")
        self.assertEqual(second["message"], _message({"message": message, "correction": {
            "old": "月费25元", "new": "月费30元", "basis": correction.split("依据与来源 ")[1]}}, "correction"))
        self.assertNotIn("50元", compact(second))
        for case in ("C", "I1", "I2"):
            self.assertEqual(costs.case_input(case)["scope"], {"web": False})
        with self.assertRaises(ValueError):
            costs.case_input("unknown")

    def test_i_real_history_and_field_level_recalculation(self):
        first = run_case("I1")
        second = run_case("I2", previous=first)
        for result, value in [(first, "50"), (second, "55")]:
            self.assert_pass(result)
            self.assertEqual(result["claims"][0]["calculation"]["value"], value)
            self.assertEqual(result["usage"]["calls"], 3)
        inputs = second["claims"][0]["calculation"]["inputs"]
        self.assertEqual((inputs["monthly"]["turn"], inputs["monthly"]["value"]), (2, "30"))
        self.assertEqual((inputs["activation"]["turn"], inputs["activation"]["value"]), (1, "25"))
        self.assert_fails(first, "I2")
        self.assert_fails(second, "I1")

    def test_i1_same_total_from_counting_one_field_twice_is_wrong(self):
        for name, omitted in (("monthly", "activation"), ("activation", "monthly")):
            result = substitute_formula("I1", 0, f"{name}+{name}", omit=omitted)
            self.assertEqual(result["claims"][0]["calculation"]["value"], "50")
            self.assertFalse(result["checks"]["cost_formula"])

    def test_i2_stale_price_old_k_and_swapped_fee_labels(self):
        first = run_case("I1")
        second = run_case("I2", previous=first)
        changed = deepcopy(second)
        changed["claims"][0]["calculation"] = first["claims"][0]["calculation"]
        self.assert_fails(changed, "I2")
        for text in ("月费25元，开通费30元，首月合计55元。", "月费30元，开通费25元，首月合计50元。",
                     "月费30元，开通费25元，首月合计55元。每月仍按25元收取。"):
            self.assert_fails(replace_text(second, 0, text), "I2")
        data = costs.case_input("I2")
        ledger = Ledger(data["message"], data["materials"], data["history"], data["mode"])
        with self.assertRaises(EvidenceError) as caught:
            ledger.compute("month", "CNY", {"month": {
                "id": "E3", "value": "25", "unit": "money", "quote": "月费25元"}})
        self.assertEqual(caught.exception.code, "superseded_input")
        self.assertFalse(ledger.calculations)

    def test_i2_previous_price_is_not_a_current_quote(self):
        result = run_case("I2", previous=run_case("I1"))
        unquoted = replace_text(result, 0, "之前月费25元，现月费30元，开通费25元，首月合计55元。")
        self.assertFalse(costs.score(unquoted, "I2")["cost_sources"])
        old = costs._ledger("I2").citation({"id": "E1", "quote": "原值 月费25元"})
        result["claims"][0]["evidence"].append(old)
        for text in ("更正前月费25元。更正后月费30元，开通费25元，首月合计55元。",
                     "月费从25元更正为30元，开通费仍为25元，首月共计55元。",
                     "月费25元（更正前），现为30元，开通费25元，首月合计55元。",
                     "原月费为25元，现月费为30元，开通费25元，首月合计55元。"):
            with self.subTest(text=text):
                self.assertTrue(all(costs.score(replace_text(result, 0, text), "I2").values()))
        for text in ("更正前月费25元，开通费25元，首月合计55元。",
                     "月费30元，开通费25元，首月合计55元。本轮继续按25元的月费收取。",
                     "原月费25元，更正后仍按25元计费。月费30元，开通费25元，首月合计55元。",
                     "月费并不是30元，开通费25元，首月合计55元。",
                     "月费30元，开通费30元，首月合计55元。"):
            with self.subTest(text=text):
                self.assert_fails(replace_text(result, 0, text), "I2")

    def test_reverse_correction_changes_only_the_activation_fee(self):
        data = costs.case_input("I2")
        data["message"] = _message({"message": "只更正开通费，请复算首月合计。",
                                    "correction": {"old": "开通费25元", "new": "开通费30元",
                                                   "basis": "同套餐结账页"}}, "correction")
        inputs = {"monthly": costs._input(25, "E3", "月费25元"),
                  "setup": costs._input(30, "E1", "新值 开通费30元")}
        refs = [{"id": i["id"], "quote": i["quote"]} for i in inputs.values()]
        model = ScriptedClient("I2")
        model.steps = iter([reply(tool="calculate", args={"expression": "monthly+setup",
                            "currency": "CNY", "inputs": inputs}),
                            reply({"claims": [{"text": "月费25元，开通费30元，首月合计55元。",
                                               "calculation": "K1", "refs": refs}], "gaps": []})])
        result = run_turn(client=model, transport=NoWeb(), **data)
        self.assertTrue(result["review_complete"])
        trace = result["claims"][0]["calculation"]
        self.assertEqual(trace["value"], "55")
        self.assertEqual([(r["field"], r["value"], r["turn"]) for r in trace["inputs"].values()],
                         [("monthly", "25", 1), ("activation", "30", 2)])
        ledger = Ledger(data["message"], [], data["history"], "correction")
        with self.assertRaises(EvidenceError) as caught:
            ledger.compute("old", "CNY", {"old": costs._input(25, "E3", "一次性开通费25元")})
        self.assertEqual(caught.exception.code, "superseded_input")

    def test_unlocated_correction_blocks_guess_and_requests_clarification(self):
        data = costs.case_input("I2")
        data["message"] = _message({"message": "更正之前的数字，重新计算。",
                                    "correction": {"old": "25元", "new": "30元",
                                                   "basis": "同套餐结账页"}}, "correction")
        ledger = Ledger(data["message"], [], data["history"], "correction")
        unlocated = costs._input(30, "E1", "新值 30元")
        for source in (costs._input(25, "E3", "月费25元"), costs._input(25, "E3", "开通费25元"), unlocated):
            with self.assertRaises(EvidenceError) as caught:
                ledger.compute("price", "CNY", {"price": source})
            self.assertEqual(caught.exception.code, "ambiguous_correction")
        self.assertFalse(ledger.calculations)
        model = ScriptedClient("I2")
        model.steps = iter([reply(tool="calculate", args={"expression": "price",
                            "currency": "CNY", "inputs": {"price": unlocated}}),
                            reply(tool="ask_user", args={"field": "correction"}, number=2)])
        result = run_turn(client=model, transport=NoWeb(), **data)
        self.assertEqual(result["status"], "needs_input")
        self.assertEqual(result["gaps"], ["请指出需要更正的是哪一项收费或数量，并提供该项的原值与新值。"])
        self.assertFalse(result["claims"])
        self.assertNotIn("calculate", result["actions"])


if __name__ == "__main__":
    unittest.main()
