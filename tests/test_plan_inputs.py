"""V2.4 fee-tool input checks. All data are synthetic and local."""
from copy import deepcopy
import json
import unittest

from agent.billing import build_plan
from agent.dispatch import _failure
from agent.evidence import Ledger
from agent.plan_inputs import PlanInputError, normalize_plan
from tests.test_billing import ledger, source, staged, opening, traces


def single(text="使用四个月", price="月费14元", question=None, terms=None):
    book = ledger(question or text, terms or price + "。无其他费用。")
    args = dict(goal="period_cost", currency="CNY", horizon="use",
                refs={"use": source("E1", text), "p": source("E2", price)},
                charges=[dict(kind="recurring", price="p", basis="month")])
    return book, args


class PlanInputTest(unittest.TestCase):
    def test_shorthand_has_no_side_effects_and_is_idempotent(self):
        book, args = single()
        original = deepcopy(args)
        fixed, changes = normalize_plan(book, args)
        self.assertEqual(args, original)
        self.assertEqual(book.calculations, {})
        self.assertEqual(book.version, 2)
        self.assertEqual(changes, ["horizon", "price", "single_rate"])
        self.assertEqual(fixed["refs"]["use"], source("E1", "使用四个月", 4, "months"))
        self.assertEqual(fixed["charges"][0], dict(kind="recurring", basis="month", stages=[{"price": "p"}]))
        self.assertEqual(normalize_plan(book, fixed), (fixed, []))
        self.assertEqual(traces(build_plan(book, fixed, "P1"))[0]["value"], "56")

    def test_partial_fields_are_filled_independently_per_role(self):
        book, args = staged()
        refs = args["refs"]
        del refs["use"]["unit"]
        del refs["limit"]["value"]
        refs["low"] = source("E2", "起始阶段持续3个月，每月9元")
        fixed, changed = normalize_plan(book, args)
        self.assertEqual(changed, ["horizon", "stage", "price"])
        self.assertEqual([t["value"] for t in traces(build_plan(book, fixed, "P1"))], ["27", "75", "102"])

    def test_quantity_year_month_and_money_are_not_interchangeable(self):
        book, args = single("使用两年", "每席年费12.50美元", "购买三席，使用两年")
        args["currency"] = "USD"
        args["refs"]["q"] = source("E1", "购买三席")
        args["charges"][0].update(basis="year", quantity="q")
        fixed, changed = normalize_plan(book, args)
        self.assertIn("quantity", changed)
        self.assertEqual(fixed["refs"]["q"]["unit"], "count")
        self.assertEqual(fixed["refs"]["use"]["unit"], "years")
        self.assertEqual(traces(build_plan(book, fixed, "P1"))[-1]["value"], "75.00")

    def test_remaining_periods_are_bound_from_the_payment_record(self):
        book, args = single("还要付多少", "月费14元", terms="还有待付3期。月费14元。")
        args.update(goal="remaining_due")
        args["refs"]["use"] = source("E2", "待付3期")
        fixed, _ = normalize_plan(book, args)
        self.assertEqual(fixed["refs"]["use"]["unit"], "periods")
        self.assertEqual(traces(build_plan(book, fixed, "P1"))[-1]["value"], "42")

    def test_ordinal_and_free_references_stay_semantic(self):
        book, args = opening()
        self.assertEqual(normalize_plan(book, args), (args, []))
        for period in ("首月", "第1个月"):
            book, args = single("使用三个月", "每月14元", terms=period + "免费。之后每月14元。")
            args["refs"]["free"] = source("E2", period + "免费")
            args["charges"][0] = dict(kind="recurring", basis="month",
                                      stages=[dict(price="free", duration_ref="free"), dict(price="p")])
            fixed, _ = normalize_plan(book, args)
            self.assertEqual(fixed["refs"]["free"], args["refs"]["free"])
            self.assertEqual(traces(build_plan(book, fixed, "P1"))[-1]["value"], "28")

    def test_wrong_horizon_and_undefined_refs_share_one_safe_observation(self):
        book, args = staged()
        args["horizon"] = "limit"
        args["coverage_refs"] = ["do-not-echo-raw-key"]
        original = deepcopy(args)
        with self.assertRaises(PlanInputError) as caught:
            normalize_plan(book, args)
        response = _failure(caught.exception)
        self.assertEqual(args, original)
        self.assertEqual(response["next"], "revise_args")
        self.assertEqual(response["code"], "wrong_duration_source")
        self.assertEqual(response["errors"][0]["candidate_sources"], ["E1"])
        self.assertEqual(response["errors"][1]["path"], "coverage_refs[0]")
        self.assertEqual(response["errors"][1]["code"], "missing_input")
        text = json.dumps(response, ensure_ascii=False)
        self.assertNotIn("do-not-echo", text)
        self.assertNotIn("6个月", text)
        self.assertNotIn("3个月", text)

    def test_undefined_refs_are_capped_and_located(self):
        book, args = staged()
        args["charges"][0]["condition_refs"] = ["r1", "r2"]
        args["charges"][0]["stages"][0]["condition_refs"] = ["r3", "r4", "r5"]
        with self.assertRaises(PlanInputError) as caught:
            normalize_plan(book, args)
        self.assertEqual(len(caught.exception.errors), 4)
        self.assertEqual(caught.exception.errors[2]["path"], "charges[0].stages[0].condition_refs[0]")

    def test_incorrect_value_unit_currency_and_reference_are_not_repaired(self):
        for override, code in [({"value": "4"}, "amount_mismatch"), ({"unit": "years"}, "unit_mismatch"),
                               ({"currency": "USD"}, "currency_mismatch"), ({"quote": "月费15元"}, "invalid_quote"),
                               ({"quote": "14"}, "invalid_quote"), ({"id": "E95"}, "stale_reference")]:
            with self.subTest(override=override):
                book, args = single()
                args["refs"]["p"].update(override)
                with self.assertRaises(PlanInputError) as caught:
                    normalize_plan(book, args)
                self.assertEqual(caught.exception.code, code)

    def test_ambiguous_or_unsupported_numbers_require_new_arguments(self):
        for price in ("每月9元或10元", "每月2元，开通费2元", "每月-1元", "每月1234567890元",
                      "月费0.0000001元", "月费9元已取消", "月费并非9元"):
            with self.subTest(price=price), self.assertRaises(PlanInputError):
                normalize_plan(*single(price=price))
        with self.assertRaises(PlanInputError):
            normalize_plan(*single(terms="月费14元。月费14元。"))
        for use in ("使用0个月", "使用1.5个月", "使用12个月或24个月", "首月和使用4个月"):
            with self.subTest(use=use), self.assertRaises(PlanInputError):
                normalize_plan(*single(use))

    def test_shorthand_never_turns_a_limited_rate_into_a_constant_rate(self):
        for terms in ("前两个月每月9元。", "首月每月9元。", "体验价持续2个月，每月9元。",
                      "每月9元，优惠期为3个月。", "每月9元。此后每月14元。",
                      "体验价持续两个月。每月9元。", "体验价持续2个月，每月9元。此后每月23元。",
                      "前两个月每月9元，之后每月20元。"):
            with self.subTest(terms=terms), self.assertRaises(PlanInputError):
                normalize_plan(*single(price="每月9元", terms=terms))
        book, args = single()
        args["charges"][0]["stages"] = [{"price": "p"}]
        with self.assertRaises(PlanInputError):
            normalize_plan(book, args)

    def test_activation_fee_does_not_limit_a_constant_rate(self):
        for extra in ("首次开通时收一次性开通费8元", "开通费优惠期为3个月，另收一次性开通费8元"):
            book, args = single(question="我准备新开通，使用四个月", terms=extra+"，月费14元。无其他费用。")
            args["refs"].update(start=source("E1", "我准备新开通"), once=source("E2", "一次性开通费8元"))
            args["charges"].append(dict(kind="once", event="start", price="once"))
            fixed, _ = normalize_plan(book, args)
            self.assertEqual([x["value"] for x in traces(build_plan(book, fixed, "P1"))], ["56", "8", "64"])

    def test_conditional_request_cannot_become_an_unqualified_amount(self):
        for period in ("首月", "使用四个月"):
            book, args = single(period, question="如果我现在开通，" + period + "要多少钱？")
            with self.assertRaises(PlanInputError) as caught:
                normalize_plan(book, args)
            self.assertEqual(caught.exception.code, "scenario_required")
            args["goal"] = "scenario"
            fixed, _ = normalize_plan(book, args)
            self.assertTrue(all(x["assumptions"] for x in traces(build_plan(book, fixed, "P1"))))

    def test_no_duration_choice_cannot_be_resolved_by_clipping_or_using_terms(self):
        for question in ("不按4个月算", "页面显示4个月", "3个月或4个月还没决定", "至少4个月", "使用2到4个月",
                         "客服建议使用4个月", "广告写着4个月", "最低期限为4个月", "使用4个月左右"):
            with self.subTest(question=question), self.assertRaises(PlanInputError):
                normalize_plan(*single("4个月", question=question))
        book, args = single("多少钱", terms="前3个月，月费14元。")
        args["refs"]["use"] = source("E2", "前3个月")
        with self.assertRaises(PlanInputError) as caught:
            normalize_plan(book, args)
        self.assertEqual(caught.exception.code, "duration_missing")
        self.assertNotIn("candidate_sources", caught.exception.errors[0])

    def test_clear_change_and_unrelated_ambiguity_do_not_block_an_explicit_term(self):
        for q in ("不按3个月，改按4个月。", "使用4个月，我还不确定算新开通还是续订。"):
            book, args = single("4个月", question=q)
            fixed, _ = normalize_plan(book, args)
            self.assertEqual(fixed["refs"]["use"]["value"], "4")

    def test_superseded_price_is_blocked_and_valid_historical_term_survives(self):
        book, args = single()
        history = [{"message": book.records["E1"]["content"], "mode": "normal", "materials": [
            {"kind": "text", "label": "模拟价格", "content": book.records["E2"]["content"]}]}]
        edit = "重算\n用户更正识别\n原值 月费14元\n新值 月费20元\n依据与来源 已核对"
        revised = Ledger(edit, [], history, "correction")
        args["refs"]["use"]["id"] = "E2"
        args["refs"]["p"]["id"] = "E3"
        with self.assertRaises(PlanInputError) as caught:
            normalize_plan(revised, args)
        self.assertEqual(caught.exception.code, "superseded_input")
        args["refs"]["p"] = source("E1", "新值 月费20元")
        fixed, _ = normalize_plan(revised, args)
        self.assertEqual(traces(build_plan(revised, fixed, "P2"))[-1]["value"], "80")

    def test_historical_horizon_cannot_override_a_new_normal_request(self):
        _, args = single()
        history = [dict(message="使用四个月", mode="normal")]
        book = Ledger("改用2个月", [dict(kind="text", label="模拟价格", content="月费14元。")], history, "normal")
        args["refs"]["use"]["id"] = "E3"
        with self.assertRaises(PlanInputError) as caught:
            normalize_plan(book, args)
        self.assertEqual(caught.exception.code, "wrong_duration_source")
        self.assertEqual(caught.exception.errors[0]["candidate_sources"], ["E1"])
