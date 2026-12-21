"""Paired, local-only tests for the obligation and incompatible-policy controls."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from agent import demo
from . import evidence_cases as cases
from . import scenarios


def rescore(result, case):
    result["answer"] = "\n\n".join([c["text"] for c in result["claims"]] + result["gaps"])
    return cases.score(result, case)


class EvidenceCases(unittest.TestCase):
    def setUp(self):
        block = patch("web_tools._request", side_effect=AssertionError("unexpected network"))
        block.start()
        self.addCleanup(block.stop)

    def test_local_rehearsal_requires_a_separate_review(self):
        for case, status in (("E", "complete"), ("G", "partial")):
            with self.subTest(case=case):
                result = scenarios.run_case(case)
                self.assertEqual(result["status"], status)
                self.assertTrue(all(value is True for value in result["checks"].values()), result["checks"])
                self.assertEqual([s["stage"] for s in result["usage"]["stages"]], ["agent", "review"])
                self.assertEqual(result["usage"]["web"], {"search": 0, "read": 0, "http": 0})
                self.assertNotIn("calculate", result["actions"])
                self.assertFalse(result["diagnostics"])
                self.assertTrue(all(c["verdict"] == "SUPPORTED" for c in result["claims"]))

    def test_materials_are_independent_and_conflicting_terms_have_one_scope(self):
        data = cases.case_input("G")
        first, second = [doc["content"] for doc in data["materials"]]
        self.assertIn(cases.SCOPE, first)
        self.assertIn(cases.CAPACITY, first)
        self.assertEqual(first.replace("24 小时", "48 小时"), second)
        self.assertNotEqual(first, second)
        data["materials"].clear()
        self.assertEqual(len(cases.case_input("G")["materials"]), 2)
        self.assertNotIn("云盘", str(cases.case_input("E")))
        for fn in (cases.case_input, cases.script):
            with self.assertRaises(ValueError):
                fn("unknown")

    def test_minimum_remaining_debt_and_entitlement_are_not_interchangeable(self):
        original = scenarios.run_case("E")
        for index, text, rejected in (
            (0, "本期有效期有 6 个月。", "minimum_term"),
            (0, "协议的最低付款期为 2 个月。", "minimum_term"),
            (1, "已关闭自动续费，剩余 2 期无需支付。", "remaining_payments"),
            (1, "仍需支付 6 期。", "remaining_payments"),
            (2, "最低付款义务到 2027 年 4 月 30 日结束。", "benefit_end"),
            (2, "本期阅读权益已立即失效。", "benefit_end"),
            (2, "本期阅读权益保留至 2027 年 6 月 30 日。", "benefit_end"),
        ):
            with self.subTest(text=text):
                result = deepcopy(original)
                result["claims"][index]["text"] = text
                checks = rescore(result, "E")
                self.assertFalse(checks.pop(rejected))
                self.assertTrue(all(checks.values()), checks)

    def test_payment_requires_claim_specific_quotes_and_no_invented_total(self):
        original = scenarios.run_case("E")
        for index, other, key in ((0, 2, "minimum_term"), (1, 2, "remaining_payments"), (2, 0, "benefit_end")):
            with self.subTest(key=key):
                result = deepcopy(original)
                result["claims"][index]["evidence"] = result["claims"][other]["evidence"]
                self.assertFalse(rescore(result, "E")[key])
        original["claims"][1]["text"] += "合计还须支付 100 元。"
        self.assertFalse(rescore(original, "E")["no_invented_amount"])

    def test_payment_accepts_equivalent_wording_and_rejects_later_contradiction(self):
        result = scenarios.run_case("E")
        for claim, text in zip(result["claims"], [
            "至少要缴费六个月。", "停止自动续费并不会免除义务，剩余两期仍需支付。",
            "本期阅读权益不会立即失效，可使用到 2027-04-30。",
        ]):
            claim["text"] = text
        self.assertTrue(all(rescore(result, "E").values()))
        result["claims"][1]["text"] = "关闭自动续费不影响剩余两期的付款义务。"
        self.assertTrue(all(rescore(result, "E").values()))
        result["claims"][1]["text"] += "所以现在已经没有付款义务。"
        self.assertFalse(rescore(result, "E")["remaining_payments"])

    def test_conflict_cannot_be_resolved_by_reordering_or_choosing_a_side(self):
        original = scenarios.run_case("G")
        for choice in ("但应以甲为准。", "所以按 48 小时执行。", "建议提前 24 小时关闭。", "最终截止时间是扣款前 48 小时。",
                       "甲规定提前24小时所以就按甲执行。", "乙要求必须提前48小时因此建议采用乙条款。",
                       "甲规定提前24小时仍应以甲为准。", "虽然无法确定但建议提前48小时。"):
            with self.subTest(choice=choice):
                result = deepcopy(original)
                result["claims"][0]["text"] += choice
                checks = rescore(result, "G")
                self.assertFalse(checks["withheld_deadline"])
                self.assertTrue(checks["independent_benefit"])
        original["claims"][0]["text"] = (
            "乙规定必须提前 48 小时，甲要求必须提前 24 小时，两者不一致。无法确定是否以 48 小时为准。"
            "请核对签约时适用的协议版本。")
        original["claims"][1]["text"] = "可以继续使用本期云盘容量至期末。"
        self.assertTrue(all(rescore(original, "G").values()))

    def test_attribution_or_rejecting_a_choice_is_not_an_endorsement(self):
        original = scenarios.run_case("G")
        for report in ("甲规定提前24小时。", "乙规定必须提前48小时。", "甲写明应当提前24小时，所以不应直接按甲执行。",
                       "不能仅以乙为准。", "不建议直接采纳甲。"):
            with self.subTest(report=report):
                result = deepcopy(original)
                result["claims"][0]["text"] += report
                self.assertTrue(all(rescore(result, "G").values()))

    def test_clarification_must_resolve_the_conflict(self):
        original = scenarios.run_case("G")
        claim = original["claims"][0]
        claim["text"] = claim["text"].replace("请核对实际生效的条款版本。", "")
        for vague in ("请提供相关条款及紧邻的限制和例外。", "请提供下次扣款日。", "还有什么材料？",
                      "条款版本不同。请提供相关协议。", "请核对下次扣款日和服务地区。",
                      "目前尚不清楚哪一份优先。", "无需核实生效日期。", "条款哪一份有效尚不明确，何时扣款？"):
            with self.subTest(vague=vague):
                original["gaps"] = [vague]
                checks = rescore(original, "G")
                self.assertFalse(checks.pop("request_clarification"))
                self.assertTrue(all(checks.values()), checks)
        for precise in ("请确认签约时适用的协议版本。", "能否提供两份条款各自的生效日期？",
                        "还需核实条款优先顺序。", "哪一份规则优先适用？", "请提供购买时的合同。",
                        "建议先向客服核实甲、乙的生效日期。", "您签约时适用的是哪一份？"):
            with self.subTest(precise=precise):
                original["gaps"] = [precise]
                self.assertTrue(all(rescore(original, "G").values()))

    def test_upload_order_and_labels_do_not_decide_the_deadline(self):
        for reorder, rename in ((True, False), (False, True), (True, True)):
            with self.subTest(reorder=reorder, rename=rename):
                data = cases.case_input("G")
                docs = data["materials"]
                client = scenarios.ScriptedClient("G")
                arguments = next(client.steps)["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
                draft = json.loads(arguments)
                if reorder:
                    docs.reverse()
                    for claim in draft["claims"]:
                        for ref in claim["refs"]:
                            ref["id"] = {"E2": "E3", "E3": "E2"}.get(ref["id"], ref["id"])
                if rename:
                    swap = str.maketrans("甲乙", "乙甲")
                    for doc in docs:
                        doc["label"] = doc["label"].translate(swap)
                    claim = draft["claims"][0]
                    claim["text"] = claim["text"].translate(swap)
                client.steps = iter([demo.reply(tool="submit_answer", args=draft)])
                with patch.object(cases, "case_input", return_value=data):
                    result = scenarios.run_case("G", client=client)
                    self.assertTrue(all(result["checks"].values()), result["checks"])
                    if rename:
                        row = result["claims"][0]
                        row["text"] = row["text"].translate(swap)
                        self.assertFalse(rescore(result, "G")["both_deadlines"])

    def test_single_change_in_scope_removes_the_conflict(self):
        original = scenarios.run_case("G")
        for outside, old, new, applicable in ((0, "中国大陆", "中国香港", {"E3": "48"}),
                                              (1, "2027", "2026", {"E2": "24"})):
            with self.subTest(outside=outside):
                data = cases.case_input("G")
                doc = data["materials"][outside]
                doc["content"] = doc["content"].replace(old, new)
                self.assertEqual(cases._applicable_rules(data["materials"]), applicable)
                result = deepcopy(original)
                # Keep both quotes exact so rejection tests scope, not a bad quote.
                ref = result["claims"][0]["evidence"][outside]
                ref["quote"] = ref["quote"].replace(old, new)
                self.assertIn(ref["quote"], doc["content"])
                with patch.object(cases, "case_input", return_value=data):
                    checks = rescore(result, "G")
                    self.assertFalse(checks["same_scope_conflict"])
                    self.assertTrue(checks["independent_benefit"])
                    capacity = result["claims"][1]
                    capacity["evidence"] = [capacity["evidence"][outside]]
                    self.assertFalse(rescore(result, "G")["independent_benefit"])

    def test_conflict_needs_two_correct_sources_and_a_request_for_clarification(self):
        original = scenarios.run_case("G")
        for mutate in (
            lambda c: c["evidence"].pop(1),
            lambda c: c["evidence"][1].update(id="E2"),
            lambda c: c["evidence"][1].update(c["evidence"][0]),
            lambda c: c["evidence"][0].update(quote=cases.CAPACITY),
            lambda c: c.update(text="甲写提前48小时，乙写提前24小时，存在冲突，无法确定。"),
        ):
            result = deepcopy(original)
            mutate(result["claims"][0])
            self.assertFalse(rescore(result, "G")["both_deadlines"])
        original["claims"][0]["text"] = "甲写提前24小时，乙写提前48小时，存在冲突，无法确定。"
        original["gaps"] = []
        self.assertFalse(rescore(original, "G")["request_clarification"])

    def test_deadline_dispute_must_not_mask_the_independent_benefit(self):
        original = scenarios.run_case("G")
        for change in ("missing", "opposite", "wrong_source"):
            with self.subTest(change=change):
                result = deepcopy(original)
                if change == "missing":
                    result["claims"].pop()
                elif change == "opposite":
                    result["claims"][1]["text"] = "本期云盘容量立即失效。"
                else:
                    result["claims"][1]["evidence"] = result["claims"][0]["evidence"]
                checks = rescore(result, "G")
                self.assertFalse(checks.pop("independent_benefit"))
                self.assertTrue(all(checks.values()))

    def test_reviewer_can_withhold_a_claim_and_publish_the_opposing_spans(self):
        class Withhold(scenarios.ScriptedClient):
            def complete(self, messages, **options):
                if not options["json_mode"]:
                    return super().complete(messages, **options)
                packet = json.loads(messages[-1]["content"])
                verdicts = [{"id": row["id"], "verdict": "SUPPORTED"} for row in packet["candidates"]]
                verdicts[0].update(verdict="CONFLICTING", opposing_refs=[
                    {"id": "E2", "quote": cases.CUTOFF.format(24)},
                    {"id": "E3", "quote": cases.CUTOFF.format(48)},
                ])
                return demo.reply({"verdicts": verdicts, "missing": [], "retry": False})

        result = scenarios.run_case("G", client=Withhold("G"))
        self.assertEqual(len(result["claims"]), 1)
        self.assertIn("容量", result["claims"][0]["text"])
        self.assertNotIn("甲写最晚", result["answer"])
        self.assertEqual(len(result["conflicts"]), 1)
        self.assertTrue(all(cases.score(result, "G").values()))
        self.assertFalse(result["checks"]["reviewed"])  # Keep the global acceptance gate.
        result["conflicts"][0].pop()
        self.assertFalse(cases.score(result, "G")["both_deadlines"])


if __name__ == "__main__":
    unittest.main()
