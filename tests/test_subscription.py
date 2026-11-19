import json
import unittest
from pathlib import Path

from subscription import analyze


EXAMPLES = json.loads((Path(__file__).resolve().parent / "fixtures/pricing_cases.json").read_text(encoding="utf-8"))


def check_example(index):
    case = EXAMPLES[index]
    return analyze(case["offer"], case["terms"], case["months"])


def fact(result, label):
    return next(item for item in result["facts"] if item["label"] == label)


class SubscriptionTest(unittest.TestCase):
    def test_complete_material_supports_cost_and_extra_charge(self):
        result = check_example(0)
        self.assertEqual(result["questions"], [])
        self.assertEqual(result["estimate"]["amount"], "1.00 元")
        self.assertEqual(result["estimate"]["extra_period"], "26.00 元")
        self.assertEqual(fact(result, "取消截止时间")["values"][0]["sources"], [{
            "source": "补充条款", "quote": "请在下次扣费前至少 24 小时关闭自动续费",
        }])

    def test_missing_exit_terms_block_total_until_supplied(self):
        missing = check_example(1)
        self.assertIsNone(missing["estimate"])
        self.assertEqual(fact(missing, "续费价格")["status"], "found")
        self.assertEqual(fact(missing, "取消截止时间")["status"], "missing")
        complete = analyze(EXAMPLES[1]["offer"], EXAMPLES[0]["terms"], 3)
        self.assertEqual(complete["estimate"]["amount"], "51.00 元")

    def test_conflicting_renewal_prices_report_both_evidence_sources(self):
        result = check_example(2)
        self.assertIsNone(result["estimate"])
        renewal = fact(result, "续费价格")
        self.assertEqual(renewal["status"], "conflict")
        self.assertEqual(
            [(value["text"], value["sources"][0]["source"]) for value in renewal["values"]],
            [("25.00 元", "开通页面"), ("30.00 元", "补充条款")],
        )

    def test_cost_includes_minimum_term_and_preserves_cents(self):
        offer = "首月 1.98 元，次月起每月 2.35 元，连续包月。最低订阅期限为 3 个月。"
        result = analyze(offer, EXAMPLES[0]["terms"], 1)
        self.assertEqual(result["estimate"]["months"], 3)
        self.assertEqual(result["estimate"]["amount"], "6.68 元")

    def test_nonrenewing_one_month_plan_needs_no_exit_conditions(self):
        result = analyze("首月 5 元，按月计费，到期不自动续费。无最低订阅期限。", "", 1)
        self.assertEqual(result["estimate"]["amount"], "5.00 元")
        self.assertIsNone(result["estimate"]["extra_period"])
        self.assertEqual(fact(result, "取消截止时间")["status"], "not_applicable")

    def test_price_range_does_not_produce_single_amount(self):
        offer = EXAMPLES[0]["offer"].replace("1 元", "￥1元～￥5")
        result = analyze(offer, EXAMPLES[0]["terms"], 1)
        self.assertEqual(fact(result, "首期价格")["status"], "missing")
        self.assertIsNone(result["estimate"])

    def test_multiple_pricing_stages_need_verification(self):
        terms = EXAMPLES[0]["terms"] + "第三个月起每月 30 元。"
        self.assertIsNone(analyze(EXAMPLES[0]["offer"], terms, 3)["estimate"])

    def test_nonmonthly_price_conflicts_with_monthly_assumption(self):
        terms = EXAMPLES[0]["terms"] + "续费价格 25 元/年。"
        result = analyze(EXAMPLES[0]["offer"], terms, 1)
        self.assertIsNone(result["estimate"])
        self.assertEqual(fact(result, "计费周期")["status"], "conflict")

    def test_exit_fee_requires_separate_verification(self):
        terms = EXAMPLES[0]["terms"] + "提前解约会收取 20 元手续费。"
        self.assertIsNone(analyze(EXAMPLES[0]["offer"], terms, 1)["estimate"])

    def test_rejects_invalid_request(self):
        for offer, terms, months in ((" ", "", 1), ("首月1元", "", 25), ("首月1元", "", True)):
            with self.subTest(months=months), self.assertRaises(ValueError):
                analyze(offer, terms, months)


if __name__ == "__main__":
    unittest.main()
