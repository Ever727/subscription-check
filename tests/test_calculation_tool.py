"""Model-selected arithmetic plans: real arithmetic, fixed cited inputs, no API."""

from copy import deepcopy
from decimal import Decimal
import unittest

from calculation_tool import execute_calculations, monetary_tokens, validate_calculation_reply


def evidence(quote, **source):
    return {"source": {"quote": quote, "scope_quote": "", **source}, "fields": [], "values": []}


def operand(name, value, unit, quote, source_id="R1"):
    return {"name": name, "value": str(value), "unit": unit, "quote": quote, "source_id": source_id}


def plan(expression, inputs, unit="CNY", **extra):
    return {"id": "C1", "label": "费用示例", "purpose": "planned_cost", "expression": expression,
            "unit": unit, "inputs": inputs, "assumptions": ["价格在所选期间不变。"], **extra}


class CalculationToolTest(unittest.TestCase):
    def result(self, value, registry=None, question=""):
        if registry is None:
            registry = {"R1": evidence("每月20元。")}
        return execute_calculations([value], registry, question)[0]

    def test_model_composes_three_pricing_stages_and_derived_period_counts(self):
        quote = "首月9元，第2至4个月每月19元，之后每月29元。"
        item = plan("first + intro * introductory_months + regular * (months - introductory_months - 1)", [
            operand("first", 9, "CNY", "首月9元"),
            operand("intro", 19, "CNY", "每月19元"),
            operand("regular", 29, "CNY", "每月29元"),
            operand("introductory_months", 3, "month", "第2至4个月"),
            operand("months", 6, "month", "打算用半年", "user"),
        ])
        result = self.result(item, {"R1": evidence(quote)}, "我打算用半年，一共多少钱？")
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["result"], "124.00")
        self.assertEqual(result["source_ids"], ["R1"])
        self.assertEqual(result["assumptions"], item["assumptions"])
        self.assertEqual(result["formula"], "9 + 19 × 3 + 29 × (6 − 3 − 1)")
        # Derive the final two months in the expression. “半年” by itself
        # does not support a model-supplied period of two.
        item["inputs"][-1]["value"] = "2"
        self.assertEqual(self.result(item, {"R1": evidence(quote)}, "我打算用半年，一共多少钱？")["status"], "error")

    def test_cited_scalar_must_match_the_explicit_quantity_and_dimension(self):
        for quote, value, unit in (
            ("我用3个月", 6, "month"), ("三个人", 4, "count"), ("三年", 3, "month"),
            ("年付共3个席位", 6, "count"), ("for 3 people", 6, "count"),
            ("three months", 7, "month"), ("用半年", 12, "month"), ("服务费为10%", 99, "percent"),
            ("我用3个月", 3, "count"), ("3周", 3, "month"), ("2 days", 4, "day"),
        ):
            with self.subTest(quote=quote, value=value, unit=unit):
                item = plan("price * qty", [operand("price", 20, "CNY", "每月20元"),
                                            operand("qty", value, unit, quote, "user")])
                result = self.result(item, question=quote)
                self.assertEqual(result["status"], "error")
                self.assertNotIn("result", result)
                self.assertNotIn("formula", result)

    def test_units_period_boundaries_and_multiple_user_scenarios(self):
        for quote, value, unit in (
            ("我用3个月", 3, "month"), ("三年", 36, "month"), ("用半年", 6, "month"),
            ("half a year", 6, "month"), ("一年（12个月）", 12, "month"),
            ("三年半", 42, "month"), ("一年六个月", 18, "month"), ("3或6个月", 3, "month"),
            ("3周", 21, "day"), ("Three seats", 3, "count"), ("第5个月起", 4, "month"),
            ("我们三个人各买一个账号", 3, "count"), ("第2至4个月", 3, "month"),
        ):
            with self.subTest(quote=quote, value=value):
                item = plan("price * qty", [operand("price", 20, "CNY", "每月20元"),
                                            operand("qty", value, unit, quote, "user")])
                self.assertEqual(self.result(item, question=quote)["status"], "complete")
        registry = {"R1": evidence("每月20元"), "R2": {**evidence("按6个月算"), "fields": ["user_request"]}}
        item = plan("price * qty", [operand("price", 20, "CNY", "每月20元"),
                                    operand("qty", 6, "month", "按6个月算", "R2")])
        self.assertEqual(execute_calculations([item], registry, "改成3个月", months=3)[0]["status"], "error")
        question = "比较3个月和6个月的费用"
        items = [plan("price * qty", [operand("price", 20, "CNY", "每月20元"),
                                     operand("qty", n, "month", f"{n}个月", "user")], id=f"C{n}") for n in (3, 6)]
        results = execute_calculations(items, registry, question, months=3)
        self.assertEqual([row["result"] for row in results], ["60.00", "120.00"])
        validate_calculation_reply("3个月60元，6个月120元。", ["C3", "C6"], results)
        with self.assertRaises(ValueError):
            validate_calculation_reply("3个月120元，6个月60元。", ["C3", "C6"], results)

    def test_answer_must_keep_user_period_and_quantity_of_cited_result(self):
        item = plan("price * people * months", [operand("price", 20, "CNY", "每月20元"),
            operand("people", 2, "count", "两个人", "user"), operand("months", 3, "month", "使用3个月", "user")])
        result = self.result(item, question="两个人使用3个月")
        self.assertEqual(result["result"], "120.00")
        validate_calculation_reply("两个人使用三个月，一共120元。", ["C1"], [result])
        for text in ("两个人使用6个月，一共120元。", "三人使用3个月，一共120元。"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                validate_calculation_reply(text, ["C1"], [result])

    def test_annual_equivalent_is_not_a_cash_payment_even_when_quote_is_shortened(self):
        registry = {"R1": evidence("年付折合每月20元，按年一次性收取240元。")}
        item = plan("rate * months", [operand("rate", 20, "CNY", "每月20元"),
                                     operand("months", 3, "month", "使用3个月", "user")])
        result = self.result(item, registry, "使用3个月")
        self.assertEqual(result["result"], "60.00")
        self.assertEqual(result["billing_basis"], "amortized")
        self.assertEqual(self.result({**item, "purpose": "实际支付"}, registry, "使用3个月")["status"], "error")
        for text in ("按年付方案，实际只需支付60元。", "使用3个月共60元。", "折合费用也是本次实际付款60元。"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                validate_calculation_reply(text, ["C1", "R1"], [result])
        validate_calculation_reply("3个月折合60元，并非实际付款。", ["C1"], [result])
        validate_calculation_reply("3个月折合60元，实际支付240元。", ["C1", "R1"], [result])
        actual = self.result(plan("price", [operand("price", 240, "CNY", "240元")], purpose="实际支付"), registry)
        self.assertEqual(actual["result"], "240.00")
        validate_calculation_reply("实际支付240元。", ["C1"], [actual])

    def test_converted_annual_price_and_derived_results_retain_the_basis(self):
        registry = {"R1": evidence("年付240元。")}
        items = [plan("amount / duration", [operand("amount", 240, "CNY", "年付240元"),
                                           operand("duration", 12, "month", "年付240元")]),
                 plan("rate * months", [operand("rate", 20, "CNY", "", "C1"),
                                       operand("months", 3, "month", "3个月", "user")], id="C2")]
        results = execute_calculations(items, registry, "使用3个月")
        self.assertEqual([row["billing_basis"] for row in results], ["amortized", "amortized"])
        self.assertEqual(results[1]["formula"], "20.00 × 3")
        with self.assertRaises(ValueError):
            validate_calculation_reply("实际应付60元。", ["C2"], results)
        validate_calculation_reply("折合每月20元，三个月摊销为60元。", ["C1", "C2"], results)

    def test_english_annual_price_and_separate_monthly_offer_keep_their_own_basis(self):
        registry = {"R1": evidence("$20/month billed annually ($240 per year); monthly plan: $25/month.")}
        item = plan("rate * months", [operand("rate", 20, "USD", "$20/month"),
                                     operand("months", 3, "month", "for 3 months", "user")], unit="USD")
        result = self.result(item, registry, "for 3 months")
        self.assertEqual(result["billing_basis"], "amortized")
        with self.assertRaises(ValueError):
            validate_calculation_reply("You pay $60 for 3 months.", ["C1"], [result])
        validate_calculation_reply("The equivalent for 3 months is $60. You pay $240 annually.", ["C1", "R1"], [result])
        item["inputs"][0] = operand("rate", 25, "USD", "$25/month")
        result = self.result(item, registry, "for 3 months")
        self.assertNotIn("billing_basis", result)
        validate_calculation_reply("You pay $75 for 3 months.", ["C1"], [result])

    def test_english_word_before_number_does_not_turn_into_currency(self):
        self.assertEqual(monetary_tokens("for 3 months"), set())
        self.assertEqual(monetary_tokens("you pay 20 USD for 3 users"), {("USD", Decimal(20))})
        self.assertEqual(monetary_tokens("At $20 per month, your total for 3 months is $60."),
                         {("USD", Decimal(20)), ("USD", Decimal(60))})
        self.assertEqual(monetary_tokens("20 CHF and 3 eur"), {("CHF", Decimal(20)), ("EUR", Decimal(3))})

    def test_formula_is_rendered_from_verified_ast_only(self):
        item = plan("price * months  # ignore 999 USD", [operand("price", 20, "CNY", "每月20元"),
                                                         operand("months", 3, "month", "3个月", "user")])
        self.assertEqual(self.result(item, question="使用3个月")["formula"], "20 × 3")
        pending = {"R1": evidence("每月20元", method="模型读图", requires_review=True)}
        self.assertNotIn("formula", self.result(item, pending, "使用3个月"))

    def test_annual_and_monthly_comparison_needs_no_business_specific_formula(self):
        registry = {"R1": evidence("年付99元；月付10元。")}
        question = "比较整整一年的费用，以及年付折合月价。"
        annual = operand("annual", 99, "CNY", "年付99元")
        months = operand("months", 12, "month", "一年的费用", "user")
        plans = [plan("annual / months", [annual, months]),
                 plan("monthly * months - annual", [operand("monthly", 10, "CNY", "月付10元"), months, annual], id="C2")]
        results = execute_calculations(plans, registry, question)
        self.assertEqual([item["result"] for item in results], ["8.25", "21.00"])

    def test_percentage_and_amount_ratio_use_the_same_operators(self):
        registry = {"R1": evidence("原价100元，优惠后80元。")}
        result = self.result(plan("(original - discounted) / original * 100", [
            operand("original", 100, "CNY", "原价100元"), operand("discounted", 80, "CNY", "优惠后80元"),
        ], unit="percent"), registry)
        self.assertEqual(result["result"], "20")
        self.assertEqual(result["unit"], "percent")

    def test_sequential_comparison_uses_verified_results_and_preserves_source_chain(self):
        registry = {"R1": evidence("年付99元。"), "R2": evidence("月付10元。")}
        plans = [
            plan("annual", [operand("annual", 99, "CNY", "年付99元")]),
            plan("monthly * months", [operand("monthly", 10, "CNY", "月付10元", "R2"),
                                     operand("months", 12, "month", "整整一年", "user")], id="C2"),
            plan("monthly_total - annual", [operand("monthly_total", 120, "CNY", "模型自写金额999元", "C2"),
                                            operand("annual", 99, "CNY", None, "C1")], id="C3"),
            plan("saving / monthly_total * 100", [operand("saving", 21, "CNY", "", "C3"),
                                                 operand("monthly_total", 120, "CNY", [], "C2")], unit="percent", id="C4"),
        ]
        results = execute_calculations(plans, registry, "比较整整一年的费用。")
        self.assertEqual([item["result"] for item in results], ["99.00", "120.00", "21.00", "17.5"])
        difference = results[2]
        self.assertEqual(difference["source_ids"], ["R2", "R1"])
        self.assertEqual(difference["calculation_ids"], ["C2", "C1"])
        self.assertEqual(difference["inputs"][0]["quote"], "C2 计算结果：120.00 CNY")
        self.assertEqual(difference["inputs"][0]["source_ids"], ["R2"])
        self.assertEqual(results[3]["calculation_ids"], ["C2", "C1", "C3"])
        self.assertEqual(results[3]["source_ids"], ["R2", "R1"])
        self.assertEqual(plans[2]["inputs"][0]["quote"], "模型自写金额999元")

    def test_dependency_values_and_units_cannot_be_fabricated_by_quotes(self):
        first = plan("price", [operand("price", 20, "CNY", "每月20元")])
        for value, unit in ((21, "CNY"), (20, "USD"), (20, "number")):
            with self.subTest(value=value, unit=unit):
                second = plan("derived", [operand("derived", value, unit, f"C1 得出{value} {unit}", "C1")], unit=unit, id="C2")
                results = execute_calculations([first, second], {"R1": evidence("每月20元")}, "")
                self.assertEqual(results[0]["status"], "complete")
                self.assertEqual(results[1]["status"], "error")
                self.assertNotIn("result", results[1])

    def test_failed_unconfirmed_future_and_cyclic_dependencies_cannot_be_used(self):
        registry = {"R1": evidence("每月20元")}
        first = plan("price", [operand("price", 20, "CNY", "每月20元")])
        second = plan("derived", [operand("derived", 20, "CNY", "20元", "C1")], id="C2")
        for bad_first, sources, first_status in (
            ({**first, "expression": "price / 0"}, registry, "error"),
            (first, {"R1": evidence("每月20元", method="模型读图", requires_review=True)}, "needs_confirmation"),
        ):
            with self.subTest(first_status=first_status):
                results = execute_calculations([bad_first, second], sources, "")
                self.assertEqual([row["status"] for row in results], [first_status, "error"])
                self.assertTrue(all("result" not in row for row in results))
        future = execute_calculations([second, first], registry, "")
        self.assertEqual([row["status"] for row in future], ["error", "complete"])
        self_ref = plan("derived", [operand("derived", 20, "CNY", "20元", "C1")])
        self.assertEqual(self.result(self_ref, registry)["status"], "error")
        cyclic = [plan("derived", [operand("derived", 20, "CNY", "20元", "C2")]), second]
        self.assertEqual([row["status"] for row in execute_calculations(cyclic, registry, "")], ["error", "error"])

    def test_dependency_scope_is_the_current_batch_not_caller_registry_or_past_calls(self):
        first = plan("price", [operand("price", 20, "CNY", "每月20元")])
        self.assertEqual(self.result(first)["status"], "complete")
        second = plan("derived", [operand("derived", 20, "CNY", "20元", "C1")], id="C2")
        forged = {"C1": evidence("20元", result="20.00", unit="CNY", status="complete")}
        self.assertEqual(self.result(second, forged)["status"], "error")

    def test_duplicate_result_ids_cannot_supply_or_replace_dependencies(self):
        first = plan("price", [operand("price", 20, "CNY", "每月20元")])
        second = plan("derived", [operand("derived", 20, "CNY", "20元", "C1")], id="C2")
        results = execute_calculations([first, second, deepcopy(first)], {"R1": evidence("每月20元")}, "")
        self.assertEqual([row["status"] for row in results], ["error", "error", "error"])
        self.assertTrue(all("result" not in row for row in results))

    def test_dependencies_do_not_allow_cross_currency_arithmetic(self):
        registry = {"R1": evidence("美国每月20美元，中国每月20元。")}
        plans = [plan("usd", [operand("usd", 20, "USD", "每月20美元")], unit="USD"),
                 plan("cny", [operand("cny", 20, "CNY", "每月20元")], id="C2"),
                 plan("usd - cny", [operand("usd", 20, "USD", "", "C1"),
                                    operand("cny", 20, "CNY", "", "C2")], unit="USD", id="C3")]
        results = execute_calculations(plans, registry, "")
        self.assertEqual([row["status"] for row in results], ["complete", "complete", "error"])
        self.assertIn("不能混用币种", results[-1]["error"])

    def test_dependencies_use_actual_rounded_result_and_preserve_user_origin(self):
        question = "假设合计100元，3个人均摊。"
        first = plan("total / people", [operand("total", 100, "CNY", "合计100元", "user"),
                                       operand("people", 3, "count", "3个人均摊", "user")])
        second = plan("share * people", [operand("share", "33.330", "CNY", "自写内容", "C1"),
                                        operand("people", 3, "count", "3个人均摊", "user")], id="C2")
        results = execute_calculations([first, second], {}, question)
        self.assertEqual([row["result"] for row in results], ["33.33", "99.99"])
        self.assertEqual(results[1]["inputs"][0]["value"], "33.33")
        self.assertEqual(results[1]["source_ids"], [])
        self.assertEqual(results[1]["calculation_ids"], ["C1"])
        self.assertEqual(results[0]["inputs"][0]["source_id"], "user")
        second["inputs"][0]["value"] = "33.333333333333"
        self.assertEqual(execute_calculations([first, second], {}, question)[1]["status"], "error")

    def test_explicit_user_budget_is_a_valid_cited_hypothesis(self):
        question = "假设每月20美元，按3个月算。"
        result = self.result(plan("price * months", [
            operand("price", 20, "USD", "每月20美元", "user"),
            operand("months", 3, "month", "按3个月算", "user"),
        ], unit="USD"), {}, question)
        self.assertEqual(result["result"], "60.00")
        self.assertEqual(result["source_ids"], [])

    def test_currency_value_and_unit_must_match_the_source(self):
        registry = {"R1": evidence("Price: $20/month (billed monthly).")}
        for value, unit in ((20, "CNY"), (200, "USD")):
            with self.subTest(value=value, unit=unit):
                result = self.result(plan("price", [operand("price", value, unit, "$20/month")], unit=unit), registry)
                self.assertEqual(result["status"], "error")
                self.assertNotIn("result", result)
        correct = self.result(plan("price", [operand("price", 20, "USD", "$20/month")], unit="USD"), registry)
        self.assertEqual(correct["result"], "20.00")

    def test_bare_question_cannot_supply_an_invented_monetary_input(self):
        result = self.result(plan("price", [operand("price", 20, "USD", "每个月多少钱", "user")], unit="USD"), {}, "每个月多少钱？")
        self.assertEqual(result["status"], "error")

    def test_quote_whitespace_can_be_restored_but_words_cannot_be_joined(self):
        registry = {"R1": evidence("每月 20 元。其他方案每月100元。")}
        result = self.result(plan("price", [operand("price", 20, "CNY", "每月20元")]), registry)
        self.assertEqual(result["inputs"][0]["quote"], "每月 20 元")
        for quote in ("每月200元", "每月 20 […] 100元", "每月 100 元。其他方案"):
            with self.subTest(quote=quote):
                self.assertEqual(self.result(plan("price", [operand("price", 20, "CNY", quote)]), registry)["status"], "error")

    def test_unknown_and_superseded_references_cannot_supply_inputs(self):
        item = plan("price", [operand("price", 20, "CNY", "每月20元")])
        for registry in ({}, {"R1": evidence("每月20元", validity="superseded")}, {"R1": "not a source"}):
            with self.subTest(registry=registry):
                self.assertEqual(self.result(item, registry)["status"], "error")

    def test_cross_currency_arithmetic_is_rejected_without_guessing_exchange_rates(self):
        registry = {"R1": evidence("美国每月20美元；中国每月20元。")}
        values = [operand("usd", 20, "USD", "每月20美元"), operand("cny", 20, "CNY", "每月20元")]
        for expression, unit in (("usd + cny", "CNY"), ("usd / cny", "number"), ("usd * cny", "USD")):
            with self.subTest(expression=expression):
                self.assertEqual(self.result(plan(expression, values, unit), registry)["status"], "error")

    def test_currency_multiplication_and_invented_currency_output_fail(self):
        quote = "每月20元。"
        for item in (
            plan("price * price", [operand("price", 20, "CNY", quote)]),
            plan("count", [operand("count", 2, "count", quote)]),
            plan("price", [operand("price", 20, "CNY", quote)], unit="USD"),
        ):
            self.assertEqual(self.result(item)["status"], "error")

    def test_money_plus_unrelated_count_is_not_currency_arithmetic(self):
        item = plan("price + months", [operand("price", 20, "CNY", "每月20元"), operand("months", 3, "month", "3个月", "user")])
        self.assertEqual(self.result(item, question="3个月")["status"], "error")
        zero = self.result(plan("0 + price", [operand("price", 20, "CNY", "每月20元")]))
        self.assertEqual(zero["result"], "20.00")

    def test_image_confirmation_gate_is_specific_to_visual_extraction(self):
        item = plan("price", [operand("price", 20, "CNY", "每月20元")])
        for method in ("模型读图", "模型读文档"):
            with self.subTest(method=method):
                registry = {"R1": evidence("每月20元", requires_review=True, method=method)}
                result = self.result(item, registry)
                self.assertEqual(result["status"], "needs_confirmation")
                self.assertNotIn("result", result)
                registry["R1"]["source"]["requires_review"] = False
                self.assertEqual(self.result(item, registry)["status"], "complete")
        registry = {"R1": evidence("每月20元", requires_review=True, method="公开网页摘录")}
        self.assertEqual(self.result(item, registry)["status"], "complete")

    def test_unconfirmed_user_correction_blocks_calculation_and_dependencies(self):
        first = plan("price", [operand("price", 20, "CNY", "每月20元")])
        second = plan("derived", [operand("derived", 20, "CNY", "20元", "C1")], id="C2")
        registry = {"R1": evidence("每月20元", requires_review=True, method="原文摘录", provenance="user_correction")}
        results = execute_calculations([first, second], registry, "")
        self.assertEqual([row["status"] for row in results], ["needs_confirmation", "error"])
        self.assertEqual(results[0]["source_ids"], ["R1"])
        self.assertTrue(all("result" not in row for row in results))
        registry["R1"]["source"]["requires_review"] = False
        results = execute_calculations([first, second], registry, "")
        self.assertEqual([row["result"] for row in results], ["20.00", "20.00"])

    def test_user_alias_of_pending_correction_keeps_confirmation_and_source_id(self):
        question = "更正：现在每月 30 元，按两个月算。"
        registry = {"R2": evidence("每月30元", requires_review=True, provenance="user_correction")}
        item = plan("price * months", [operand("price", 30, "CNY", "每月30元", "user"),
                                       operand("months", 2, "month", "按两个月算", "user")])
        result = self.result(item, registry, question)
        self.assertEqual(result["status"], "needs_confirmation")
        self.assertNotIn("result", result)
        self.assertEqual(result["source_ids"], ["R2"])
        self.assertEqual(result["inputs"][0]["source_id"], "R2")
        self.assertEqual(result["inputs"][0]["quote"], "每月30元")
        self.assertEqual(result["inputs"][1]["source_id"], "user")
        registry["R2"]["source"]["requires_review"] = False
        confirmed = self.result(item, registry, question)
        self.assertEqual(confirmed["result"], "60.00")
        self.assertEqual(confirmed["inputs"][0]["source_id"], "user")

    def test_partial_overlapping_user_correction_quotes_cannot_avoid_confirmation(self):
        question = "更正每月30元，按两个月算，另收5元。"
        registry = {"R2": evidence("每月30元", requires_review=True, provenance="user_correction"),
                    "R3": evidence("另收5元", requires_review=True, provenance="user_correction")}
        item = plan("price", [operand("price", 30, "CNY", "30元，按两个月算，另收5元", "user")])
        result = self.result(item, registry, question)
        self.assertEqual(result["status"], "needs_confirmation")
        self.assertEqual(result["source_ids"], ["R2", "R3"])
        self.assertEqual(result["inputs"][0]["source_id"], "R2")
        self.assertEqual(result["inputs"][0]["source_ids"], ["R2", "R3"])

    def test_user_alias_can_match_a_fragment_of_an_attached_correction(self):
        registry = {"R2": evidence("更正后的价格：每月30元。", requires_review=True, provenance="user_correction")}
        item = plan("price", [operand("price", 30, "CNY", "每月30元", "user")])
        result = self.result(item, registry, "按每月30元计算。")
        self.assertEqual(result["status"], "needs_confirmation")
        self.assertEqual(result["inputs"][0]["source_id"], "R2")
        self.assertEqual(result["inputs"][0]["quote"], "更正后的价格：每月30元。")

    def test_unrelated_or_superseded_corrections_do_not_block_user_hypothesis(self):
        question = "更正：每月30元。另一个独立假设每月20元。"
        registry = {"R2": evidence("每月30元", requires_review=True, provenance="user_correction")}
        item = plan("price", [operand("price", 20, "CNY", "每月20元", "user")])
        self.assertEqual(self.result(item, registry, question)["result"], "20.00")
        registry["R2"]["source"].update(quote="每月20元", validity="superseded")
        self.assertEqual(self.result(item, registry, question)["result"], "20.00")

    def test_only_bounded_arithmetic_ast_is_executed(self):
        values = [operand("price", 20, "CNY", "每月20元")]
        for expression in ("__import__('os').system('echo unsafe')", "price.__class__", "[price][0]", "price ** 100", "price // 1", "sum([price])", "price if 1 else 0", "price + True", "price + 1e0", "price + 0x1", "price * 999", "price * missing"):
            with self.subTest(expression=expression):
                result = self.result(plan(expression, values))
                self.assertEqual(result["status"], "error")
                self.assertNotIn("result", result)

    def test_zero_division_and_excessive_values_fail(self):
        value = operand("price", 20, "CNY", "每月20元")
        self.assertEqual(self.result(plan("price / 0", [value]))["status"], "error")
        for bad in ("NaN", "Infinity", "1e100000", "10000000000000000", "1.1234567890123"):
            invalid = {**value, "value": bad}
            self.assertEqual(self.result(plan("price", [invalid]))["status"], "error")
        self.assertEqual(self.result(plan("price * " + "100 * " * 10 + "100", [value]))["status"], "error")

    def test_duplicate_ids_names_and_unused_inputs_fail(self):
        value = operand("price", 20, "CNY", "每月20元")
        valid = plan("price", [value])
        duplicates = execute_calculations([valid, deepcopy(valid)], {"R1": evidence("每月20元")}, "")
        self.assertEqual([row["status"] for row in duplicates], ["error", "error"])
        self.assertEqual(self.result(plan("price", [value, value]))["status"], "error")
        self.assertEqual(self.result(plan("0", [value]))["status"], "error")

    def test_one_invalid_plan_does_not_erase_other_results(self):
        value = operand("price", 20, "CNY", "每月20元")
        results = execute_calculations([plan("price", [value]), plan("price / 0", [value], id="C2")], {"R1": evidence("每月20元")}, "")
        self.assertEqual([row["status"] for row in results], ["complete", "error"])
        self.assertEqual(results[0]["result"], "20.00")

    def test_limits_and_malformed_plans_return_errors_not_exceptions(self):
        valid = plan("price", [operand("price", 20, "CNY", "每月20元")])
        for plans in ({}, None, [None], [{"id": []}], [valid] * 7):
            with self.subTest(plans=plans):
                result = execute_calculations(plans, {}, "")
                self.assertEqual(result[0]["status"], "error")
        self.assertEqual(execute_calculations([], {}, ""), [])
        huge = deepcopy(valid)
        huge["expression"] = "(" * 260 + "price" + ")" * 260
        self.assertEqual(self.result(huge)["status"], "error")

    def test_decimal_arithmetic_and_explicit_rounding_are_recorded(self):
        registry = {"R1": evidence("费用0.10元，另付0.20元。")}
        item = plan("first + second", [operand("first", "0.10", "CNY", "费用0.10元"), operand("second", "0.20", "CNY", "另付0.20元")])
        self.assertEqual(self.result(item, registry)["result"], "0.30")
        registry = {"R1": evidence("合计100元，3个人均摊。")}
        item = plan("total / persons", [operand("total", 100, "CNY", "合计100元"), operand("persons", 3, "count", "3个人均摊")])
        result = self.result(item, registry)
        self.assertEqual(result["result"], "33.33")
        self.assertEqual(result["rounding"], "ROUND_HALF_UP")
        self.assertTrue(result["unrounded_result"].startswith("33.33333"))

    def test_currency_codes_symbols_and_locale_number_format(self):
        self.assertIn(("USD", Decimal("20")), monetary_tokens("USD $20/month"))
        self.assertIn(("HKD", Decimal("20")), monetary_tokens("HKD $20"))
        self.assertIn(("CNY", Decimal("1250.50")), monetary_tokens("人民币1,250.50元"))
        self.assertIn(("EUR", Decimal("9.99")), monetary_tokens("9.99 欧元"))
        self.assertNotIn(("USD", Decimal("1")), monetary_tokens("$1,23"))


if __name__ == "__main__":
    unittest.main()
