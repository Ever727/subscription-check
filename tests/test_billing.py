"""Plan-level counterexamples, independent per-cycle oracle and source checks."""
from copy import deepcopy
from decimal import Decimal
import json
import unittest
from unittest.mock import patch

from agent.billing import build_plan
from agent.evidence import EvidenceError, Ledger
from calculator import calculate


def source(key, quote, value=None, unit="money"):
    result = {"id": key, "quote": quote}
    if value is not None:
        result.update(value=str(value), unit=unit)
    return result


def ledger(message, text):
    return Ledger(message, [{"kind": "text", "label": "模拟价格", "content": text}], [], "normal")


def staged(months=6, duration=3, first=9, later=25):
    question = f"使用{months}个月"
    limit = f"起始阶段持续{duration}个月"
    price = f"每月{first}元"
    after = f"之后每月{later}元"
    terms = f"{limit}，{price}。{after}。无其他费用。"
    args = dict(goal="period_cost", currency="CNY", horizon="use",
                refs={"use": source("E1", question, months, "months"),
                      "limit": source("E2", limit, duration, "months"),
                      "low": source("E2", limit+"，"+price, first),
                      "high": source("E2", after, later),
                      "scope": source("E2", "无其他费用。")},
                charges=[{"kind": "recurring", "basis": "month",
                          "stages": [{"price": "low", "duration_ref": "limit"}, {"price": "high"}]}],
                coverage_refs=["scope"])
    return ledger(question + "一共多少钱？", terms), args


def opening():
    text = "月费25元，另收一次性开通费25元。无其他费用。"
    data = ledger("我想新开通，算算首月费用。", text)
    args = dict(goal="first_period", currency="CNY", horizon="start",
                refs={"start": source("E1", "首月"), "a": source("E2", "月费25元", 25),
                      "b": source("E2", "一次性开通费25元", 25),
                      "scope": source("E2", "无其他费用。")},
                charges=[{"kind": "recurring", "basis": "month",
                          "stages": [{"price": "a"}]},
                         {"kind": "once", "price": "b"}], coverage_refs=["scope"])
    return data, args


def traces(plan):
    return [i["calculation"] for i in plan["items"]]


class BillingTest(unittest.TestCase):
    def test_optional_duration_and_ordinary_remaining_reference(self):
        for months in (2, 6):
            data, args = staged(months)
            steps = args["charges"][0]["stages"]
            args["refs"]["remaining"] = args["refs"].pop("limit")
            steps[0]["duration_ref"] = "remaining"
            rows = traces(build_plan(data, args, "P2"))
            self.assertEqual(rows[0]["billing"]["cycles"], min(months, 3))
            self.assertEqual(rows[-1]["value"], "18" if months == 2 else "102")

    def test_other_charge_does_not_change_the_monthly_duration(self):
        _, args = opening()
        args.update(goal="period_cost", horizon="use")
        args["refs"]["use"] = source("E1", "使用4个月", 4, "months")
        args["refs"]["start"] = source("E1", "新开通")
        args["charges"][1]["event"] = "start"
        for text in ("月费25元，首月另收一次性开通费25元", "首月另收一次性开通费25元，月费25元",
                     "月费25元，前两个月另有权益", "月费25元，开通费优惠期为3个月，另收一次性开通费25元"):
            with self.subTest(text=text):
                if "开通费" not in text:
                    text += "。另收一次性开通费25元"
                data = ledger("新开通，使用4个月", text + "。无其他费用。")
                rows = traces(build_plan(data, args, "P1"))
                self.assertEqual([row["value"] for row in rows], ["100", "25", "125"])

    def test_invalid_duration_returns_actionable_stage_error(self):
        data, args = staged()
        args["refs"]["alias"] = source("E1", "6个月", 6, "months")
        args["refs"]["after"] = source("E2", "之后每月25元")
        args["refs"]["bad"] = source("E2", "之后每月25元", 25, "months")
        for index, invalid, code in (
                (0, {}, "invalid_stage"),
                (0, dict(duration_ref="use"), "invalid_stage"),
                (0, dict(duration_ref="alias"), "invalid_stage"),
                (0, dict(duration_ref="limit", length="limit"), "invalid_stage"),
                (1, dict(duration_ref="high"), "unit_mismatch"),
                (1, dict(duration_ref="after"), "unit_mismatch"),
                (1, dict(duration_ref="bad"), "unit_mismatch"),
                (1, dict(duration_ref="remaining"), "missing_input")):
            with self.subTest(index=index, args=invalid):
                steps = [dict(price="low", duration_ref="limit"), dict(price="high")]
                steps[index] = dict(price=steps[index]["price"], **invalid)
                args["charges"][0]["stages"] = steps
                with self.assertRaises(EvidenceError) as caught:
                    build_plan(data, args, "P1")
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(caught.exception.path, f"charges[0].stages[{index}].duration_ref")
                self.assertIn("duration_ref", str(caught.exception))
                self.assertIn('"price"', str(caught.exception))
        self.assertFalse(data.calculations)

    def test_duration_ref_rejects_ambiguous_legacy_or_first_month_reference(self):
        data, args = opening()
        step = args["charges"][0]["stages"][0]
        step["length"] = "remaining"
        with self.assertRaises(EvidenceError) as caught:
            build_plan(data, args, "P1")
        self.assertEqual(caught.exception.code, "invalid_stage")
        del step["length"]
        args["refs"]["remaining"] = source("E1", "首月费用")
        for ref in ("start", "remaining"):
            step["duration_ref"] = ref
            with self.assertRaises(EvidenceError) as caught:
                build_plan(data, args, "P1")
            self.assertEqual(caught.exception.code, "invalid_stage")

    def test_free_duration_cannot_be_extended_by_leaving_out_duration_ref(self):
        args = dict(goal="period_cost", currency="CNY", horizon="use",
                    refs={"use": source("E1", "使用6个月", 6, "months"),
                          "free": source("E2", "免费"), "scope": source("E2", "无其他费用。")},
                    coverage_refs=["scope"], charges=[dict(kind="recurring", basis="month", stages=[dict(price="free")])])
        for clause in ("免费期2个月", "2个月免费", "免费2个月", "首月免费"):
            with self.subTest(clause=clause):
                with self.assertRaises(EvidenceError) as caught:
                    build_plan(ledger("使用6个月", clause + "。无其他费用。"), args, "P1")
                self.assertEqual(caught.exception.code, "invalid_stage")

    def test_duration_ref_must_not_silently_extend_a_limited_rate(self):
        data, args = staged()
        args["charges"][0]["stages"] = [dict(price="low")]
        for terms in ("起始阶段持续3个月，每月9元。", "每月9元，优惠期为3个月。"):
            case = ledger("使用6个月", terms + "无其他费用。")
            args["refs"]["low"] = source("E2", "每月9元", 9)
            args["refs"]["limit"] = source("E2", "3个月", 3, "months")
            args["refs"].pop("high", None)
            with self.assertRaises(EvidenceError) as caught:
                build_plan(case, args, "P1")
            self.assertEqual(caught.exception.path, "charges[0].stages[0].duration_ref")
            args["charges"][0]["stages"][0]["duration_ref"] = "limit"
            partial = build_plan(case, args, "P1")
            self.assertEqual(partial["gaps"], ["price"])
            self.assertEqual(traces(partial)[-1]["billing"]["role"], "subtotal")
            self.assertEqual(traces(partial)[-1]["value"], "27")
            del args["charges"][0]["stages"][0]["duration_ref"]

    def test_last_stage_may_also_have_a_fixed_limit(self):
        data = ledger("使用8个月", "首月免费，接着2个月每月8元。无其他费用。")
        terms = [dict(price="free", duration_ref="free"), dict(price="rate")]
        args = dict(goal="period_cost", currency="CNY", horizon="use",
                    refs={"use": source("E1", "使用8个月", 8, "months"),
                          "free": source("E2", "首月免费"),
                          "second": source("E2", "接着2个月", 2, "months"),
                          "rate": source("E2", "每月8元", 8),
                          "scope": source("E2", "无其他费用。")},
                    coverage_refs=["scope"], charges=[dict(kind="recurring", basis="month", stages=terms)])
        with self.assertRaises(EvidenceError) as caught:
            build_plan(data, args, "P1")
        self.assertEqual(caught.exception.path, "charges[0].stages[1].duration_ref")
        terms[1]["duration_ref"] = "second"
        partial = build_plan(data, args, "P2")
        self.assertEqual(partial["gaps"], ["price"])
        self.assertEqual([r["value"] for r in traces(partial)], ["0", "16", "16"])

    def test_stage_length_cannot_alias_horizon_or_minimum(self):
        data, args = staged()
        args["charges"][0]["stages"][0]["duration_ref"] = "alias"
        args["refs"]["alias"] = source("E1", "6个月", 6, "months")
        with self.assertRaises(EvidenceError) as err:
            build_plan(data, args, "P1")
        self.assertEqual(err.exception.code, "invalid_stage")
        for term in ("最低期限6个月", "最少订6个月", "6个月起订"):
            updated = ledger(data.records["E1"]["content"], term + "。" + data.records["E2"]["content"])
            args["refs"]["alias"]["id"] = "E2"
            with self.assertRaises(EvidenceError) as err:
                build_plan(updated, args, "P2")
            self.assertEqual(err.exception.code, "unit_mismatch")

    def test_bound_price_suffix_survives_a_short_quote(self):
        args = dict(goal="period_cost", currency="CNY", horizon="use",
                    refs={"use": source("E1", "2个月", 2, "months"), "p": source("E2", "20元", 20)},
                    charges=[dict(kind="recurring", basis="month", stages=[dict(price="p")])])
        for suffix in ("/年", "／ 年", "/席/年", "/季度", "每年", "/year", "/次"):
            with self.subTest(suffix=suffix), self.assertRaises(EvidenceError) as err:
                build_plan(ledger("使用2个月", "会员20元" + suffix), args, "P1")
            self.assertEqual(err.exception.code, "unit_mismatch")
        plan = build_plan(ledger("使用2个月", "会员20元/月"), args, "P2")
        self.assertEqual(traces(plan)[-1]["value"], "40")

    def test_remaining_entitlement_is_not_a_debt(self):
        args = dict(goal="remaining_due", currency="CNY", horizon="left",
                    refs={"left": source("E2", "尚余2个月", 2, "months"),
                          "p": source("E2", "月费20元", 20)},
                    charges=[dict(kind="recurring", basis="month", stages=[dict(price="p")])])
        for term in ("已付清，权益尚余2个月", "会员有效期尚余2个月", "尚余2个月", "使用期尚余2个月"):
            with self.subTest(term=term), self.assertRaises(EvidenceError) as err:
                build_plan(ledger("还要付多少？", term + "。月费20元。无其他费用。"), args, "P1")
            self.assertEqual(err.exception.code, "duration_missing")
        args["refs"]["left"]["quote"] = "还需支付2个月"
        result = build_plan(ledger("还要付多少？", "还需支付2个月。月费20元。"), args, "P2")
        self.assertEqual(traces(result)[-1]["value"], "40")

    def test_shorter_than_intro_and_intersection(self):
        for months, amounts in [(1, [9, 9]), (2, [18, 18]), (3, [27, 27]), (4, [27, 25, 52]),
                                (6, [27, 75, 102]), (7, [27, 100, 127])]:
            data, args = staged(months)
            original = deepcopy(args)
            plan = build_plan(data, args, "P1")
            rows = traces(plan)
            self.assertEqual([Decimal(x["value"]) for x in rows], amounts)
            self.assertEqual(rows[-1]["billing"]["role"], "total")
            self.assertEqual(rows[-1]["billing"]["depends_on"], [r["id"] for r in rows[:-1]])
            self.assertEqual(rows[0]["billing"]["end"], min(months, 3))
            if months > 3:
                self.assertEqual(rows[1]["billing"]["start"], 4)
                self.assertIn("第4", plan["items"][1]["text"])
                self.assertTrue(any(r["id"] == "E1" for r in plan["items"][1]["evidence"]))
            self.assertEqual(data.calculations, {})
            self.assertEqual(original, args)
            json.dumps(plan)

    def test_per_month_oracle_and_factors(self):
        for first, later in [(9, 25), ("2.75", "12.30"), (13, 13)]:
            for period in (1, 2, 3, 5):
                previous = 0
                for months in range(1, 10):
                    rates = [Decimal(first if i < period else later) for i in range(months)]
                    result = build_plan(*staged(months, period, first, later), "P1")
                    total = traces(result)[-1]
                    self.assertEqual(Decimal(total["value"]), sum(rates))
                    self.assertEqual(Decimal(total["value"]) - previous, rates[-1])
                    self.assertEqual(total["billing"]["factors"].get("low"), min(months, period))
                    self.assertEqual(total["billing"]["factors"].get("high", 0), max(0, months - period))
                    previous = sum(rates)

    def test_same_price_is_not_the_same_item(self):
        data, args = opening()
        out = traces(build_plan(data, args, "P1"))
        self.assertEqual([r["value"] for r in out], ["25", "25", "50"])
        self.assertEqual(out[-1]["billing"]["factors"], {"a": 1, "b": 1})
        self.assertEqual([r["billing"]["price_ref"]["field"] for r in out[:-1]],
                         ["monthly", "activation"])
        args["charges"][1] = deepcopy(args["charges"][0])
        args["refs"]["alias"] = source("E2", "月费25元，另收", 25)
        args["charges"][1]["stages"][0]["price"] = "alias"
        with self.assertRaises(EvidenceError) as e:
            build_plan(data, args, "P2")
        self.assertEqual(e.exception.code, "duplicate_charge")
        self.assertEqual(data.calculations, {})

    def test_invalid_periods_figures_and_sources(self):
        data, args = staged()
        for key, override in (("use", dict(id="E2", quote="持续3个月", value="3")),
                              ("use", dict(value="3")), ("use", dict(unit="count")),
                              ("low", dict(unit="months")), ("low", dict(currency="USD")),
                              ("low", dict(quote="起始阶段每月9元")), ("high", dict(id="E8")),
                              ("limit", dict(unit="count")), ("limit", dict(value="2.5"))):
            with self.subTest(key=key, override=override):
                altered = deepcopy(args)
                altered["refs"][key].update(override)
                with self.assertRaises(EvidenceError) as caught:
                    build_plan(data, altered, "P1")
                self.assertTrue(caught.exception.path)
                self.assertEqual(data.calculations, {})

    def test_no_intermediate_remaining_or_untethered_extension(self):
        data, args = staged()
        del args["charges"][0]["stages"][0]["duration_ref"]
        with self.assertRaises(EvidenceError):
            build_plan(data, args, "P1")
        args["charges"][0]["stages"].pop()
        with self.assertRaises(EvidenceError):
            build_plan(data, args, "P1")

    def test_missing_rate_reports_only_covered_amount(self):
        data, args = staged()
        args["charges"][0]["stages"].pop()
        args["refs"].pop("high")
        args.pop("coverage_refs")
        data = ledger("使用6个月", "起始阶段持续3个月，每月9元。之后价格待定。")
        args["refs"].pop("scope")
        result = build_plan(data, args, "P1")
        self.assertEqual(result["gaps"], ["price"])
        summary = traces(result)[-1]
        self.assertEqual(summary["value"], "27")
        self.assertEqual(summary["billing"]["role"], "subtotal")
        self.assertNotIn("6个月合计", result["items"][-1]["text"])

    def test_correction_is_selective_and_ambiguous_corrections_are_not_usable(self):
        data, args = opening()
        history = [dict(message=data.records["E1"]["content"], mode="normal",
                        materials=[dict(kind="text", label="价格", content=data.records["E2"]["content"])])]
        for key, term in [("a", "月费"), ("b", "开通费"), ("a", "")]:
            with self.subTest(term=term):
                updated = deepcopy(args)
                msg = f"重算首月合计。\n用户更正识别\n原值 {term}25元\n新值 {term}30元\n依据与来源 我核对过了"
                changed = Ledger(msg, [], history, "correction")
                for ref in updated["refs"].values():
                    if ref["id"] == "E2":
                        ref["id"] = "E3"
                with self.assertRaises(EvidenceError):
                    build_plan(changed, updated, "P2")
                updated["refs"][key] = source("E1", "新值 " + term + "30元", 30)
                if not term:
                    with self.assertRaises(EvidenceError) as caught:
                        build_plan(changed, updated, "P2")
                    self.assertEqual(caught.exception.code, "ambiguous_correction")
                    continue
                revised = build_plan(changed, updated, "P2")
                amounts = ["30", "25", "55"] if key == "a" else ["25", "30", "55"]
                self.assertEqual([row["value"] for row in traces(revised)], amounts)
                self.assertIn("用户更正", revised["items"][-1]["text"])
                self.assertTrue(any(r["historical"] for r in revised["items"][-1]["evidence"]))

    def test_free_month_and_three_rates(self):
        data = ledger("连续使用5个月", "首月免费，接着2个月每月6元，之后每月10元。无其他费用。")
        args = dict(goal="period_cost", currency="CNY", horizon="use",
                    refs={"use": source("E1", "5个月", 5, "months"),
                          "free": source("E2", "首月免费"),
                          "offer": source("E2", "接着2个月", 2, "months"),
                          "fee": source("E2", "每月6元", 6),
                          "later": source("E2", "之后每月10元", 10),
                          "scope": source("E2", "无其他费用")},
                    charges=[dict(kind="recurring", basis="month",
                                  stages=[dict(duration_ref="free", price="free"),
                                          dict(duration_ref="offer", price="fee"),
                                          dict(price="later")])],
                    coverage_refs=["scope"])
        rows = traces(build_plan(data, args, "P1"))
        self.assertEqual([row["value"] for row in rows], ["0", "12", "20", "32"])
        self.assertEqual([r["billing"]["start"] for r in rows[:-1]], [1, 2, 4])
        self.assertEqual(rows[0]["display_unit"], "元")
        self.assertFalse(rows[0]["currency_verified"])

    def test_remaining_periods_require_matching_cycle(self):
        msg = "自动续费已关闭，还要付多少钱？"
        terms = "最低期限6个月，尚余2期，每月20元。"
        args = dict(goal="remaining_due", currency="CNY", horizon="left",
                    refs={"left": source("E2", "尚余2期", 2, "periods"),
                          "fee": source("E2", "每月20元", 20)},
                    charges=[dict(kind="recurring", basis="month",
                                  stages=[dict(price="fee")])])
        result = build_plan(ledger(msg, terms), args, "P1")
        self.assertIn("剩余2期", result["items"][-1]["text"])
        self.assertEqual(traces(result)[-1]["value"], "40")
        args["refs"]["fee"]["quote"] = "20元"
        with self.assertRaises(EvidenceError):
            build_plan(ledger(msg, terms.replace("每月", "价格")), args, "P1")
        args["refs"]["left"] = source("E2", "最低期限6个月", 6, "months")
        with self.assertRaises(EvidenceError):
            build_plan(ledger(msg, terms), args, "P1")

    def test_free_stage_requires_eligibility_and_a_bound(self):
        data = ledger("我是新用户，使用2个月", "仅限新用户首月免费。之后每月6元。")
        args = dict(goal="period_cost", currency="CNY", horizon="use",
                    refs={"use": source("E1", "使用2个月", 2, "months"),
                          "new": source("E1", "我是新用户"),
                          "free": source("E2", "仅限新用户首月免费"),
                          "fee": source("E2", "之后每月6元", 6)},
                    charges=[dict(kind="recurring", basis="month",
                                  stages=[dict(duration_ref="free", price="free"), dict(price="fee")])])
        stages = args["charges"][0]["stages"]
        with self.assertRaises(EvidenceError) as caught:
            build_plan(data, args, "P1")
        self.assertEqual(caught.exception.code, "eligibility_missing")
        stages[0]["condition_refs"] = ["new"]
        self.assertEqual([r["value"] for r in traces(build_plan(data, args, "P2"))], ["0", "6", "6"])
        stages.pop()
        del stages[0]["duration_ref"]
        with self.assertRaises(EvidenceError) as caught:
            build_plan(data, args, "P3")
        self.assertEqual(caught.exception.code, "invalid_stage")

    def test_declared_amount_is_not_a_rate_and_once_label_is_not_duplicated(self):
        data, args = opening()
        args["charges"][1]["label"] = "一次性开通费"
        item = build_plan(data, args, "P1")["items"][1]
        self.assertEqual(item["text"].count("一次性"), 1)
        args["refs"]["a"]["quote"] = "合计25元"
        data = ledger("首月费用", "合计25元，另收一次性开通费25元。无其他费用。")
        with self.assertRaises(EvidenceError):
            build_plan(data, args, "P2")

    def test_eligibility_cannot_be_asserted_with_a_negation_or_unrelated_quote(self):
        data, args = staged()
        args["charges"][0]["stages"][0]["condition_refs"] = ["new"]
        for quote in ("使用6个月", "我不是新用户", "新用户"):
            args["refs"]["new"] = source("E1", quote)
            for terms in ("仅限新用户。", "（仅限新用户）。"):
                text = data.records["E2"]["content"].replace("9元。", "9元" + terms)
                with self.assertRaises(EvidenceError) as caught:
                    build_plan(ledger("我不是新用户，使用6个月", text), args, "P1")
                self.assertEqual(caught.exception.code, "eligibility_missing")
        args["refs"]["new"] = source("E1", "我是新用户")
        plan = build_plan(ledger("我是新用户，使用6个月", text), args, "P1")
        self.assertIn("按新用户条件", plan["items"][-1]["text"])

    def test_only_applicable_declarative_coverage_and_no_duplicate_attachments(self):
        data, args = staged()
        data = ledger("使用6个月，有没有其他费用？", data.records["E2"]["content"].replace("无其他费用。", ""))
        data.add("其他价目", "text", "乙套餐无其他费用。", 1)
        for ref in (source("E1", "没有其他费用"), source("E3", "无其他费用")):
            args["refs"]["scope"] = ref
            self.assertEqual(traces(build_plan(data, args, "P1"))[-1]["billing"]["role"], "subtotal")
        data.add("重复上传", "text", data.records["E2"]["content"], 1)
        args["refs"]["duplicate"] = {**args["refs"]["low"], "id": "E4"}
        args["charges"].append(dict(kind="recurring", basis="month",
                                    stages=[dict(price="duplicate", duration_ref="limit")]))
        with self.assertRaises(EvidenceError) as caught:
            build_plan(data, args, "P1")
        self.assertEqual(caught.exception.code, "duplicate_charge")

    def test_unchanged_event_survives_price_correction_even_across_sentences(self):
        data, args = opening()
        args["charges"].pop()
        del args["refs"]["b"]
        for joiner in ("。外加", "。另收", "，另收"):
            terms = data.records["E2"]["content"].replace("，另收", joiner)
            history = [dict(message="我要开通", mode="normal",
                            materials=[dict(kind="text", label="说明", content=terms)])]
            updated = Ledger("首月费用\n用户更正识别\n原值 月费25元\n新值 月费30元\n依据与来源 结账页",
                             [], history, "correction")
            args["refs"]["a"] = source("E1", "新值 月费30元", 30)
            args["refs"]["scope"] = source("E3", "无其他费用。")
            with self.assertRaises(EvidenceError) as caught:
                build_plan(updated, args, "P1")
            self.assertEqual(caught.exception.code, "missing_charge")

    def test_new_team_three_seats_annual_terms(self):
        data = ledger("假如要新建1个团队，购买3席，首年总计多少？", "每席年费96美元。每个新团队开通费18美元。")
        args = dict(goal="scenario", currency="USD", horizon="first",
                    refs={"first": source("E1", "首年"),
                          "seats": source("E1", "购买3席", 3, "count"),
                          "teams": source("E1", "新建1个团队", 1, "count"),
                          "seat": source("E2", "每席年费96美元", 96),
                          "fee": source("E2", "新团队开通费18美元", 18)},
                    charges=[dict(kind="recurring", basis="year", quantity="seats",
                                  stages=[dict(price="seat")]),
                             dict(kind="once", event="teams", quantity="teams", price="fee")])
        out = build_plan(data, args, "P1")
        self.assertEqual([x["value"] for x in traces(out)], ["288", "18", "306"])
        self.assertIn("1个团队", out["items"][-1]["text"])
        self.assertIn("3席", out["items"][-1]["text"])
        self.assertTrue(all(r["assumptions"] and r["currency_verified"] for r in traces(out)))
        for field, value in (("quantity", "teams"), ("basis", "month"), ("quantity", "first")):
            with self.subTest(field=field, value=value):
                candidate = deepcopy(args)
                candidate["charges"][0][field] = value
                with self.assertRaises(EvidenceError):
                    build_plan(data, candidate, "P2")

    def test_event_and_cycle_not_interchangeable(self):
        data, args = opening()
        args["charges"][0]["stages"][0]["price"] = "b"
        args["charges"][1]["price"] = "a"
        with self.assertRaises(EvidenceError):
            build_plan(data, args, "P1")

    def test_new_horizon_with_previous_price_terms(self):
        data, args = staged()
        history = [dict(message=data.records["E1"]["content"], mode="normal",
                        materials=[dict(kind="text", label="价格", content=data.records["E2"]["content"])])]
        updated = Ledger("改为使用2个月", [], history, "normal")
        for ref in args["refs"].values():
            if ref["id"] == "E2":
                ref["id"] = "E3"
        args["refs"]["use"] = source("E2", "使用6个月", 6, "months")
        with self.assertRaises(EvidenceError):
            build_plan(updated, args, "P2")
        args["refs"]["use"] = source("E1", "使用2个月", 2, "months")
        for keep_later in (True, False):
            if not keep_later:
                args["charges"][0]["stages"].pop()
            revised = build_plan(updated, args, "P2")
            self.assertEqual([row["value"] for row in traces(revised)], ["18", "18"])
            self.assertEqual({r["id"] for r in revised["items"][-1]["evidence"]}, {"E1", "E3"})
            self.assertEqual(traces(revised)[0]["turn"], updated.turn)

    def test_scope_and_stage_conditions(self):
        data, args = staged()
        args["refs"]["condition"] = source("E2", "起始阶段")
        args["charges"][0]["stages"][0]["condition_refs"] = ["condition"]
        plan = build_plan(data, args, "P1")
        quotes = [[r["quote"] for r in item["evidence"]] for item in plan["items"]]
        self.assertIn("起始阶段", quotes[0])
        self.assertNotIn("起始阶段", quotes[1])
        self.assertIn("起始阶段", quotes[2])
        self.assertIn("无其他费用。", quotes[2])
        args.pop("coverage_refs")
        self.assertEqual(traces(build_plan(data, args, "P2"))[-1]["billing"]["role"], "subtotal")

    def test_missing_mandatory_fee_does_not_yield_a_total(self):
        data, args = opening()
        args["charges"].pop()
        for keep_ref in (True, False):
            if not keep_ref:
                args["refs"].pop("b")
            with self.assertRaises(EvidenceError) as caught:
                build_plan(data, args, "P1")
            self.assertEqual(caught.exception.code, "missing_charge")
        args["gaps"] = ["price"]
        result = build_plan(data, args, "P2")
        self.assertEqual(traces(result)[-1]["billing"]["role"], "subtotal")
        self.assertEqual(result["gaps"], ["price"])

    def test_wrong_factors_with_correct_numeric_answer_fail(self):
        with patch("agent.billing.calculate", return_value=(Decimal(27), {"price", "cycles"}, {"price": 2})):
            with self.assertRaises(EvidenceError) as caught:
                build_plan(*staged(), "P1")
            self.assertEqual(caught.exception.code, "factor_mismatch")

    def test_arithmetic_checks_units_and_preserves_count_operations(self):
        inputs = {"p": dict(unit="money", value="10"), "m": dict(unit="months", value="3"),
                  "n": dict(unit="count", value="2")}
        for expr in ("p*(m+n)", "p*max(m,n)", "p*(ceil(m)+n)", "p*(max(m,0)-n)"):
            with self.assertRaises(ValueError):
                calculate(expr, inputs)
        for expr, result in [("p*n*m", 60), ("p*min(m,1)", 10), ("p*max(m-1,0)", 20),
                             ("p*ceil(m/n)", 20), ("p*m+p*n", 50)]:
            self.assertEqual(calculate(expr, inputs)[0], result)
