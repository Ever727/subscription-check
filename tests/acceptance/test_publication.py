"""Public synthetic regressions for the pre-review checks exposed by P2."""

import json
import unittest
from copy import deepcopy
from unittest.mock import Mock

from agent import demo
from agent.budget import Budget
from agent.evidence import EvidenceError, Ledger, figures
from agent.reviewer import prepare, adjudicate
from agent.tools import Invalid, SCHEMAS, normalize_draft, validate
from storage.history import snapshot, restore
from . import cost_cases, evidence_cases, scenarios
from .runner import _case_row


def draft(step):
    fn = step["choices"][0]["message"]["tool_calls"][0]["function"]
    return json.loads(fn["arguments"])


def decision(*codes):
    return demo.reply({"verdicts": [{"id": f"C{i}", "verdict": status}
                                    for i, status in enumerate(codes, 1)],
                       "missing": [], "retry": False})


class AmountBindingTests(unittest.TestCase):
    def setUp(self):
        data = cost_cases.case_input("C")
        self.ledger = Ledger(data["message"], data["materials"], [], "normal")
        self.steps = cost_cases.script("C")[:-1]
        for step in self.steps:
            self.ledger.compute(**draft(step))
        self.claim = {"text": "连续使用6个月，合计{amount}。", "calculation": "K3",
                      "refs": [{"id": "E1", "quote": "使用6个月"}]}

    def check(self, *claims):
        return prepare(self.ledger, {"claims": list(claims), "gaps": []})

    def test_review_storage_report_use_one_rendered_statement(self):
        client = Mock()
        statements = [
            {**self.claim, "calculation": "K1"},
            {"text": "起始阶段3个月，合计{amount}。", "calculation": "K3",
             "refs": [{"id": "E2", "quote": "每月9元"}]},
            {"text": "后3个月合计{amount}。", "calculation": "K2", "refs": self.claim["refs"]},
        ]
        # Calculation order differs from both the original script and the answer.
        client.complete.side_effect = [
            self.steps[2], self.steps[1], self.steps[0],
            demo.reply(tool="submit_answer", args={"claims": statements, "gaps": []}),
            decision("SUPPORTED", "SUPPORTED", "SUPPORTED")]
        result = scenarios.run_case("C", client=client)
        self.assertTrue(all(result["checks"].values()), result["checks"])
        reviewed = json.loads(client.complete.call_args.args[0][-1]["content"])["candidates"]
        expected = ["连续使用6个月，合计102元。", "起始阶段3个月，合计27元。", "后3个月合计75元。"]
        self.assertEqual([c["text"] for c in reviewed], expected)
        self.assertEqual({r["id"] for r in reviewed[0]["evidence"]}, {"E1", "E2"})
        self.assertEqual([c["calculation"]["id"] for c in reviewed], ["K1","K3","K2"])
        turn = dict(**cost_cases.case_input("C"), result=result, model="mock", number=1)
        saved = snapshot({"revision": 1, "turns": [turn]})
        reopened = restore("test", saved)["turns"][0]["result"]
        self.assertEqual(result, reopened)
        for item in (result, reopened, _case_row("C", result)):
            self.assertEqual(item["answer"], "\n\n".join(expected))
            self.assertEqual([c["text"] for c in item["claims"]], expected)

    def test_only_exactly_one_literal_slot_can_be_filled(self):
        text = "合计{amount}"
        invalid = ["合计{amount}和{amount}", "每月9元，合计{amount}", text+"美元", text+" 元",
                   "USD "+text[2:], "￥{amount}", "合计1{amount}", "合计{{amount}}", "合计{amount.value}",
                   "合计-{amount}", "合计{amount}0", "合计{amount}个月", "合计{amount} + 9元"]
        missing = {k:v for k,v in self.claim.items() if k != "calculation"}
        accepted, rejected = self.check(*[{**self.claim, "text": t} for t in invalid],
                                        missing, {**self.claim, "calculation": "K99"})
        self.assertEqual(accepted, [])
        self.assertEqual(len(rejected), len(invalid)+2)

    def test_literal_material_not_substituted_assumptions_and_units_preserved(self):
        raw = "每席12.50美元。材料中的{amount}保持原样。"
        self.ledger = Ledger(raw, [], [], "normal")
        self.ledger.compute("n*p", "USD", {
            "n":{"unit":"count", "value":"2", "assumption":"开通2席"},
            "p":{"unit":"money", "value":"12.50", "id":"E1", "quote":raw}})
        proposed = {"text":"若开通2席，合计{amount}。", "refs":[{"id":"E1", "quote":raw}], "calculation":"K1"}
        original = deepcopy(proposed)
        items, rejected = self.check(proposed, {**proposed,"text":"合计{amount}。"})
        self.assertEqual(rejected.codes, {"C2":"missing_assumption"})
        self.assertEqual(items[0]["text"], "若开通2席，合计25.00USD。")
        self.assertEqual(items[0]["evidence"][0]["quote"], raw)
        self.assertEqual(original, proposed)
        for verdict in ("SUPPORTED", "CONDITIONAL"):
            approved = adjudicate(items, decision(verdict)["choices"][0]["message"]["content"])[0]
            self.assertEqual(bool(approved), verdict == "CONDITIONAL")

    def test_length_after_rendering_and_invalidated_source(self):
        self.ledger = Ledger("每月999999999美元", [], [], "normal")
        self.ledger.compute("p", "USD", {"p": {"id":"E1", "quote":"每月999999999美元",
                                               "value":"999999999", "unit":"money"}})
        candidate = {"text":"合计{amount}", "refs":[{"id":"E1", "quote":"每月999999999美元"}],
                     "calculation":"K1"}
        self.assertEqual(self.check({**candidate,"text":"字"*639+candidate["text"]})[1].codes,
                         {"C1":"invalid_length"})
        self.ledger.records["E1"]["version"] += 1
        self.assertEqual(self.check(candidate)[1].codes, {"C1":"superseded_input"})

    def test_amount_alone_is_not_a_positive_verdict(self):
        for text in ("每月月费{amount}。", "合计并非{amount}。", "前3个月合计{amount}。"):
            with self.subTest(text=text):
                client = Mock()
                client.complete.side_effect = [*self.steps, demo.reply({"claims":[{**self.claim,"text":text}]}),
                                               decision("INSUFFICIENT")]
                result = scenarios.run_case("C", client=client)
                self.assertEqual(result["usage"]["stages"][-1]["stage"], "review")
                self.assertIn(text.replace("{amount}", "102元"), client.complete.call_args.args[0][-1]["content"])
                self.assertFalse(result["review_complete"])
                self.assertNotIn("102元", result["answer"])

    def test_malformed_revision_keeps_valid_siblings_for_review(self):
        incomplete = demo.reply({})
        incomplete["choices"][0]["message"]["content"] = '{"claims":['
        for malformed in (demo.reply({"claims": [42]}), demo.reply({"unknown": True}), incomplete,
                          demo.reply({"claims": [self.claim, self.claim]})):
            initial = draft(cost_cases.script("C")[-1])
            initial["claims"][-1]["text"] = "合计27元＋75元＝102元。"
            client = Mock()
            client.complete.side_effect = [*self.steps, demo.reply(initial), malformed,
                                           decision("SUPPORTED", "SUPPORTED")]
            result = scenarios.run_case("C", client=client)
            self.assertEqual(result["usage"]["calls"], 6)
            self.assertEqual([c["calculation"]["value"] for c in result["claims"]], ["27","75"])
            self.assertFalse(result["review_complete"])

    def test_new_period_and_rates_are_taken_from_the_current_ledger(self):
        self.ledger = Ledger("准备使用8个月。前2个月每月11元，此后每月19元。", [], [], "normal")
        rows = {"initial": ("11", "每月11元", "money"), "regular": ("19", "每月19元", "money"),
                "duration": ("8", "使用8个月", "months"), "discount": ("2", "前2个月", "months")}
        self.ledger.compute("initial*discount+regular*(duration-discount)", "CNY", {
            key: {"id":"E1", "value":value, "quote":quote, "unit":unit}
            for key, (value, quote, unit) in rows.items()})
        claim = {"refs":[{"id":"E1", "quote":"使用8个月"}], "calculation":"K1",
                 "text":"使用8个月，合计{amount}。"}
        valid, rejected = self.check(claim, {**claim, "text":"使用8个月，合计102元。"})
        self.assertEqual(rejected.codes, {"C2":"amount_mismatch"})
        self.assertEqual(valid[0]["text"], "使用8个月，合计136元。")

    def test_initial_rate_window_is_never_the_requested_duration(self):
        start = {"id":"E2", "quote":"前2个月", "unit":"months", "value":"2"}
        price = {"id":"E2", "quote":"每月11元", "unit":"money", "value":"11"}
        duration = {"id":"E1", "quote":"使用8个月", "unit":"months", "value":"8"}
        for clause in ("前2个月每月11元", "前2个月免费，之后每月11元", "最低付费前2个月每月11元"):
            ledger = Ledger("准备使用8个月。", [{"kind":"text","label":"月付说明","content":clause}], [], "normal")
            with self.assertRaisesRegex(EvidenceError, "时长"):
                ledger.compute("p*n", "CNY", {"n":start, "p":price})
            values = {"n":start, "p":price, "m":duration}
            if clause.startswith("前2个月每月"):
                subtotal = ledger.compute("min(m,n)*p", "CNY", values)
                self.assertEqual(subtotal["value"], "22")
                self.assertEqual(subtotal["inputs"]["n"]["field"], "initial_period")
                with self.assertRaisesRegex(EvidenceError, "时长"):
                    ledger.compute("p*(m-n)", "CNY", {**values,"m":{**start}})
            else:
                with self.assertRaisesRegex(EvidenceError, "时长"):
                    ledger.compute("min(m,n)*p", "CNY", values)

    def test_correction_and_unchanged_charge_use_separate_sources(self):
        first = scenarios.run_case("I1")
        model = scenarios.ScriptedClient("I2")
        calculation, step = cost_cases.script("I2")
        refs = draft(step)["claims"][0]["refs"]
        model.steps = iter([calculation, demo.reply({"claims":[
            {"text":"按你的更正，月费30元。", "refs":[refs[0]]},
            {"text":"开通费25元。", "refs":[refs[1]]},
            {"text":"首月合计{amount}。", "refs":refs, "calculation":"K1"}]})])
        updated = scenarios.run_case("I2", client=model, previous=first)
        for result in (first, updated):
            self.assertTrue(all(result["checks"].values()), result["checks"])
        self.assertIn("合计50元", first["answer"])
        self.assertIn("合计55元", updated["answer"])
        self.assertEqual([c["evidence"][0]["turn"] for c in updated["claims"][:2]], [2, 1])

    def test_targeted_version_gap_reaches_review_with_independent_benefit(self):
        model = scenarios.ScriptedClient("G")
        original = draft(evidence_cases.script("G")[0])
        claim = original["claims"][0]
        claim["text"] = claim["text"].split("请核对")[0]
        model.steps = iter([demo.reply({**original, "gaps":["agreement_version"]})])
        result = scenarios.run_case("G", client=model)
        self.assertTrue(all(result["checks"].values()), result["checks"])
        self.assertIn("签约时适用的协议版本", result["gaps"][0])
        self.assertIn("容量保留至本期结束", result["answer"])
        self.assertEqual(result["usage"]["calls"], 2)

    def test_skip_rewrite_if_feedback_does_not_fit_or_key_is_ambiguous(self):
        for duplicate in (False, True):
            initial = draft(cost_cases.script("C")[-1])
            bad = {**initial["claims"][-1], "text":"合计101元。"}
            if duplicate:
                initial["claims"].append(bad)
            else:
                initial["claims"][-1] = bad
            def estimate(messages, tools):
                if not duplicate and any('"problems"' in (m.get("content") or "") for m in messages):
                    return 119000
                return 500
            client = Mock()
            client.complete.side_effect = [*self.steps, demo.reply(initial),
                                           decision(*(["SUPPORTED"] * (3 if duplicate else 2)))]
            result = scenarios.run_case("C", client=client, budget=Budget(estimate=estimate))
            self.assertEqual(result["usage"]["calls"], 5)
            self.assertEqual(result["usage"]["stages"][-1]["stage"], "review")
            self.assertEqual(len(result["claims"]), 3 if duplicate else 2)
            self.assertNotIn("101元", result["answer"])


class PublicationTests(unittest.TestCase):
    def test_stage_totals_are_distinct_from_unit_prices(self):
        data = cost_cases.case_input("C")
        ledger = Ledger(data["message"], data["materials"], [], "normal")
        steps = cost_cases.script("C")
        for step in steps[:-1]:
            ledger.compute(**draft(step))
        proposals = draft(steps[-1])
        first, second, total = proposals["claims"]
        first["text"] = "第一阶段为前3个月，每月9元，费用为27元。"
        second["text"] = "之后每月25元，连续使用6个月时，后3个月费用为75元。"
        total["text"] = "六个月总额为27元＋75元＝102元。"
        accepted, rejected = prepare(ledger, proposals)
        self.assertEqual([c["id"] for c in accepted], ["C1", "C2"])
        self.assertEqual(rejected.codes, {"C3": "amount_mismatch"})
        for text in ("每月费用为27元", "开通费用为27元", "每个月费用为27元"):
            self.assertFalse(list(figures(text))[-1].total)
        for text in ("每月9元，小计27元。", "每月9元，费用是27元。"):
            first["text"] = text
            self.assertNotIn("C1", prepare(ledger, proposals)[1])
        for text in ("每月9元，费用为26元。", "每月9元，费用为27美元。", "每月9元，开通费用为27元。"):
            first["text"] = text
            self.assertIn("C1", prepare(ledger, proposals)[1])

    def test_last_revision_corrects_only_the_failed_amount_and_still_requires_review(self):
        for fixed in (True, False):
            steps = cost_cases.script("C")
            initial = draft(steps[-1])
            total = initial["claims"][-1]
            total["text"] = "六个月总额为27元＋75元＝102元。"
            corrected = {**total, "text": "六个月合计102元。" if fixed else "六个月合计101元。"}
            # Even a rewrite that corrupts an unrelated sibling cannot replace it.
            unrelated = {**initial["claims"][0], "text": "这一段合计777元。"}
            model = scenarios.ScriptedClient("C")
            model.steps = iter([*steps[:-1], demo.reply(initial), demo.reply({"claims": [unrelated, corrected]})])
            result = scenarios.run_case("C", client=model)
            self.assertEqual(result["usage"]["calls"], 6)
            self.assertEqual([s["stage"] for s in result["usage"]["stages"]][-2:], ["draft", "review"])
            self.assertIn("27元", result["answer"])
            self.assertIn("75元", result["answer"])
            self.assertNotIn("777元", result["answer"])
            self.assertNotIn("101元", result["answer"])
            self.assertEqual("102元" in result["answer"], fixed)
            self.assertEqual(all(result["checks"].values()), fixed)
            self.assertEqual(result["review_complete"], fixed)
            if not fixed:
                self.assertIn("复算记录", result["answer"])
                self.assertNotIn("请补充对应条款", result["answer"])

    def test_implicit_empty_gaps_does_not_allow_invalid_or_unreviewed_claims(self):
        schema = SCHEMAS["submit_answer"][1]
        for bad in ({"claims": []}, {"claims": [{"text": "缺引用"}]},
                    {"claims": [{"text": "结论", "refs": []}], "other": []}, {"claims": [], "gaps": None}):
            with self.assertRaises(Invalid):
                validate(normalize_draft(bad), schema)
        bad = {"claims": [{"text": "已完成退款", "refs": [{"id": "E1", "quote": "已完成退款"}]}]}
        model = scenarios.ScriptedClient("E")
        model.steps = iter([demo.reply(bad), demo.reply(bad)])
        result = scenarios.run_case("E", client=model)
        self.assertFalse(result["review_complete"])
        self.assertNotIn("已完成退款", result["answer"])

    def test_first_payment_timing_keeps_actual_charge_identity(self):
        self.assertEqual([f.field for f in figures("首月需付月费25元加一次性开通费25元，合计50元。")],
                         ["monthly", "activation", ""])
        self.assertEqual(next(figures("首月优惠价25元")).field, "first")
        for case in ("I1", "I2"):
            steps = cost_cases.script(case)
            request = draft(steps[-1])
            monthly, total = (25, 50) if case == "I1" else (30, 55)
            request["claims"][0]["text"] = f"首月需付月费{monthly}元加一次性开通费25元，合计{total}元。"
            model = scenarios.ScriptedClient(case)
            model.steps = iter([steps[0], demo.reply(request)])
            result = scenarios.run_case(case, client=model)
            self.assertTrue(all(result["checks"].values()), result["checks"])
        request["claims"][0]["text"] = "首月需付月费25元加一次性开通费30元，合计55元。"
        model = scenarios.ScriptedClient("I2")
        model.steps = iter([steps[0], demo.reply(request), demo.reply(request)])
        self.assertFalse(scenarios.run_case("I2", client=model)["claims"])

    def test_source_count_requires_distinct_documents_and_cannot_buy_two_subscriptions(self):
        data = scenarios.case_input("G")
        ledger = Ledger(data["message"], data["materials"], [], "normal")
        a, b = [{"id": f"E{index}", "quote": item["content"]}
                for index, item in enumerate(data["materials"], 2)]
        question = {"id": "E1", "quote": "请核对两份规则"}
        for text, refs, expected in (
            ("两份规则冲突。", [a, b], True), ("容量规则两份一致。", [a, b], True),
            ("两份文件均未说明。", [a, a, question], False), ("三份材料均写明。", [a, b], False),
            ("我购买了两份套餐。", [a, b, question], False),
        ):
            items, _ = prepare(ledger, {"claims": [{"text": text, "refs": refs}], "gaps": []})
            self.assertEqual(bool(items), expected, text)
        ledger = Ledger("请对照两份条款，每份套餐10元", [], [], "normal")
        with self.assertRaises(EvidenceError) as caught:
            ledger.compute("p*n", "CNY", {
                "p": {"unit": "money", "value": "10", "id": "E1", "quote": "每份套餐10元"},
                "n": {"unit": "count", "value": "2", "id": "E1", "quote": "两份条款"}})
        self.assertEqual(caught.exception.code, "unit_mismatch")
