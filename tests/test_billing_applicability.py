"""Offline counterexamples for setup fees, coverage and the limits of known rates."""
from copy import deepcopy
import unittest

from agent.billing import build_plan
from agent.evidence import EvidenceError, Ledger
from tests.test_billing import ledger, source, staged, traces


TERMS = "每月14元。仅首次新开通时收一次性开通费8元，续订不收开通费。无其他费用。"


def request(intent, *, include_once=True):
    data = ledger(intent + "，连续使用4个月。", TERMS)
    args = dict(goal="period_cost", currency="CNY", horizon="h",
                refs={"h": source("E1", "连续使用4个月", 4, "months"),
                      "rate": source("E2", "每月14元", 14),
                      "scope": source("E2", "无其他费用。")},
                charges=[dict(kind="recurring", basis="month", stages=[dict(price="rate")])],
                coverage_refs=["scope"])
    if include_once:
        args["refs"]["setup"] = source("E2", "一次性开通费8元", 8)
        args["refs"]["trigger"] = source("E2", "仅首次新开通时收一次性开通费8元")
        args["charges"].append(dict(kind="once", event="trigger", price="setup"))
    return data, args


def bill(*inputs):
    return build_plan(*inputs, "P1")


def amounts(plan):
    return [row["value"] for row in traces(plan)]


class PurchaseEvents(unittest.TestCase):
    def test_new_subscription_uses_actual_request_even_when_agent_cites_fee_clause(self):
        data, args = request("我准备新开通这个套餐")
        untouched = deepcopy(args)
        plan = bill(data, args)
        self.assertEqual(args, untouched)
        self.assertEqual(amounts(plan), ["56", "8", "64"])
        self.assertTrue(traces(plan)[1]["billing"]["event_inferred"])
        evidence = plan["items"][1]["evidence"]
        self.assertTrue(any(c["kind"] == "user" and "新开通" in c["quote"] for c in evidence))
        self.assertTrue(any(c["kind"] == "text" and "开通费8元" in c["quote"] for c in evidence))
        args["refs"]["trigger"] = source("E1", "我准备新开通")
        self.assertFalse(traces(bill(data, args))[1]["billing"].get("event_inferred"))

    def test_period_cost_also_rejects_a_missing_required_setup_charge(self):
        with self.assertRaises(EvidenceError) as caught:
            bill(*request("我要新开通", include_once=False))
        self.assertEqual(caught.exception.code, "missing_charge")

    def test_unpriced_setup_is_not_a_zero_rate(self):
        terms = "每月14元。新开通时另收开通费，金额见确认页。无其他费用。"
        for intent, gap in (("本次新开通", ["price"]), ("请帮我计算", ["activation"]), ("我只续订", [])):
            data, args = request(intent, include_once=False)
            plan = bill(ledger(data.records["E1"]["content"], terms), args)
            self.assertEqual(amounts(plan), ["56", "56"])
            self.assertEqual(plan["gaps"], gap)
            self.assertEqual(traces(plan)[-1]["billing"]["role"], "subtotal" if gap else "total")
            self.assertFalse(plan.get("missing_ranges"))

    def test_renewal_does_not_pay_another_setup_fee(self):
        for intent in ("我已经开通过，这次只续订", "这次是续费，不是新开通", "我只续订，是否还收开通费",
                       "我不是新开通而是续订", "我过去开通过现在只是续订"):
            with self.subTest(intent=intent):
                data, args = request(intent)
                with self.assertRaises(EvidenceError) as caught:
                    bill(data, args)
                self.assertEqual(caught.exception.code, "event_not_applicable")
                args["charges"].pop()
                plan = bill(data, args)
                self.assertEqual(plan["gaps"], [])
                self.assertEqual(amounts(plan), ["56", "56"])
                self.assertEqual(traces(plan)[-1]["billing"]["role"], "total")
                self.assertTrue(any("续" in c["quote"] for c in plan["items"][-1]["evidence"]))
                self.assertTrue(any(c["kind"] == "text" and "续订不收" in c["quote"]
                                    for c in plan["items"][-1]["evidence"]))

    def test_unresolved_activation_does_not_consume_a_charge_or_create_a_total(self):
        for intent in ("麻烦算下这个套餐", "我不确定是新开通还是续订", "这次不新开通",
                       "我是恢复订阅", "我曾经开通", "页面写着“我准备新开通”",
                       "朋友说他要新开通", "我朋友打算新开通", "如果我新开通",
                       "我想了解新开通费", "我想了解新开通的费用", "条款：用户表示，我要新开通",
                       "新开通用户可享受优惠", "我想知道新开通要多少钱", "我先看看新开通的价格"):
            for include in (True, False):
                with self.subTest(intent=intent, include=include):
                    plan = bill(*request(intent, include_once=include))
                    self.assertEqual(amounts(plan), ["56", "56"])
                    self.assertEqual(plan["gaps"], ["activation"])
                    self.assertEqual(traces(plan)[-1]["billing"]["role"], "subtotal")

    def test_short_quote_cannot_strip_negation_or_create_a_purchase(self):
        data, args = request("我并不准备新开通")
        args["refs"]["trigger"] = source("E1", "准备新开通")
        self.assertEqual(bill(data, args)["gaps"], ["activation"])

    def test_first_period_alone_proves_only_duration(self):
        data, args = request("算算首月费用")
        args.update(goal="first_period")
        args["refs"]["h"] = source("E1", "首月")
        args["charges"][1].pop("event")
        plan = bill(data, args)
        self.assertEqual(amounts(plan), ["14", "14"])
        self.assertEqual(plan["gaps"], ["activation"])

    def test_stated_scenario_supports_conditional_amounts(self):
        data, args = request("如果我新开通")
        args["goal"] = "scenario"
        plan = bill(data, args)
        self.assertEqual(amounts(plan), ["56", "8", "64"])
        self.assertTrue(all(t["assumptions"] for t in traces(plan)))

    def test_order_image_must_identify_the_current_event(self):
        data, args = request("算一下")
        image = data.add("订阅页面", "image", "synthetic", 1)
        for words in ("新开通时收取开通费", "首月", "新开通用户专享"):
            args["refs"]["trigger"] = dict(id=image, quote=words, region="标题")
            self.assertEqual(bill(data, args)["gaps"], ["activation"])
        args["refs"]["trigger"] = dict(id=image, quote="订单类型：新开通", region="订单信息")
        plan = bill(data, args)
        self.assertEqual(amounts(plan), ["56", "8", "64"])
        self.assertTrue(any(c.get("region") == "订单信息" for c in plan["items"][1]["evidence"]))

    def test_conditional_copy_does_not_substitute_for_an_order(self):
        data, args = request("算一下")
        policy = data.add("规则", "text", "如果订单类型：首次开通，那么收取一次性费用。", 1)
        args["refs"]["trigger"] = dict(id=policy, quote="订单类型：首次开通")
        self.assertEqual(bill(data, args)["gaps"], ["activation"])

    def test_restoration_only_uses_explicit_uncontested_rule(self):
        new = "恢复订阅按新开通处理。"
        waived = "恢复订阅免收开通费。"
        for policy, include, amount, gaps in ((new, True, "64", []), (waived, False, "56", []),
                                              (new+waived, True, "56", ["activation"])):
            with self.subTest(policy=policy):
                data, args = request("本次恢复订阅", include_once=include)
                plan = bill(ledger(data.records["E1"]["content"], TERMS+policy), args)
                self.assertEqual(plan["gaps"], gaps)
                self.assertEqual(amounts(plan)[-1], amount)
                if not gaps:
                    self.assertTrue(any(c["quote"] == policy.rstrip("。") for c in plan["items"][-1]["evidence"]))

    def test_correction_preserves_the_actual_opening_not_the_old_setup_fee(self):
        data, args = request("我准备新开通")
        history = [dict(message=data.records["E1"]["content"], mode="normal",
                        materials=[dict(kind="text", label="价格", content=TERMS)])]
        for ref in args["refs"].values():
            if ref["id"] == "E2":
                ref["id"] = "E3"
        args["refs"]["setup"] = source("E1", "新值 开通费12元", 12)
        args["refs"]["h"] = source("E2", "连续使用4个月", 4, "months")
        msg = "更正开通费，其他条件不变。\n用户更正识别\n原值 开通费8元\n新值 开通费12元\n依据与来源 我核对了结账页。"
        plan = bill(Ledger(msg, [], history, "correction"), args)
        self.assertEqual(amounts(plan), ["56", "12", "68"])
        self.assertTrue(any(c["id"] == "E2" and "新开通" in c["quote"] for c in plan["items"][1]["evidence"]))
        renewal = Ledger("本次改为只续订。" + msg, [], history, "correction")
        with self.assertRaises(EvidenceError) as caught:
            bill(renewal, args)
        self.assertEqual(caught.exception.code, "event_not_applicable")

    def test_missing_prices_describe_only_the_uncovered_part(self):
        for months in (1, 2, 3, 5):
            data, args = staged(months=months, duration=2, first=6)
            args["charges"][0]["stages"].pop()
            args["refs"].pop("high")
            terms = data.records["E2"]["content"].replace("之后每月25元。", "标准月费见续订页。")
            plan = bill(ledger(data.records["E1"]["content"], terms), args)
            self.assertEqual(amounts(plan)[-1], str(min(2, months)*6))
            expected = [dict(start=3, end=months, unit="months")] if months > 2 else []
            self.assertEqual(plan.get("missing_ranges", []), expected)
            self.assertEqual(plan["summary"].get("missing_ranges", []), expected)
            self.assertEqual(plan["gaps"], ["price"] if months > 2 else [])
            self.assertEqual(traces(plan)[-1]["billing"]["role"], "subtotal" if months > 2 else "total")

    def test_missing_fee_scope_does_not_imply_missing_rates(self):
        data, args = staged()
        args.pop("coverage_refs")
        plan = bill(data, args)
        self.assertFalse(plan.get("missing_ranges"))
        self.assertFalse(plan["gaps"])
        self.assertEqual(traces(plan)[-1]["billing"]["role"], "subtotal")

    def test_introductory_rate_cannot_run_forever(self):
        for tag in ("体验价", "优惠价"):
            data, args = staged(months=7, duration=2, first=7)
            args["charges"][0]["stages"] = [dict(price="low")]
            args["refs"]["low"] = source("E2", "每月7元", 7)
            del args["refs"]["limit"]
            terms = data.records["E2"]["content"].replace("起始阶段", tag)
            with self.assertRaises(EvidenceError) as caught:
                bill(ledger(data.records["E1"]["content"], terms), args)
            self.assertEqual(caught.exception.code, "invalid_stage")
