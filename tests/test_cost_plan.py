"""Public synthetic compatibility scenarios for the legacy cost-plan engine.

Model responses are explicit fixtures, not model accuracy or production-flow
claims. Current model planning/calculation is covered by test_model_calculation_flow.
"""
from copy import deepcopy
from decimal import Decimal
import json
import unittest
from unittest.mock import Mock, patch

from answer_writer import compose_answer, evidence_registry, validate_reply
from chat_agent import analyze_chat
from cost_plan import PlanError, calculate
from exit_task import apply_review, render_context, summary_for_model
from test_agent import client_with, extracted, finding, upload, PNG


TIERS = "前3个月每月9元，之后每月25元。无最低订阅期限。"
ANNUAL = "按年购买，一年120元，全额预付，不支持部分月份购买。"


def reference(quote, source="T1", identifier=""):
    return {"source_id": source, "quote": quote, "location": "", "scope_quote": "", "evidence_id": identifier}


def number(name, value, quote="", *, unit="money", origin="material", source="T1"):
    return {"id": name, "label": name, "value": str(value), "unit": unit, "origin": origin,
            "evidence": [reference(quote, source)] if quote else []}


def plan(inputs, lines, quote, *, purpose="period_cost", months=6, currency="CNY", source="T1", **extra):
    return {"purpose": purpose, "currency": currency, "coverage": "complete", "horizon_months": months,
            "assumptions": [], "unknowns": [], "rules": [reference(quote, source)], "inputs": inputs,
            "lines": [{"label": label, "expression": expression, "kind": "charge"} for label, expression in lines], **extra}


def tier_plan(*, source="T1"):
    return plan([number("early", 9, TIERS, source=source), number("regular", 25, TIERS, source=source),
                 number("promo", 3, TIERS, unit="months", source=source),
                 number("months", 6, unit="months", origin="duration")],
                [("优惠期", "early * min(months, promo)"), ("后续期", "regular * max(months - promo, 0)")], TIERS, source=source)


def response(calculation, *, findings=(), observations=(), cautions=(), **intent):
    data = extracted(*findings, observations=observations, cautions=cautions, plan={"same_subscription": True, "focus": "cost", "allow_web": False, **intent})
    body = json.loads(data["output"][0]["content"][0]["text"])
    body["calculation"] = calculation
    data["output"][0]["content"][0]["text"] = json.dumps(body, ensure_ascii=False)
    return data


def submit(raw, message=None, *, months=6, previous=None, kind="supplement", findings=(), observations=(), cautions=(), attachments=None):
    if message is None:
        message = f"按{months}个月算。\n" + TIERS
    quote = f"按{months}个月算" if months is not None else ""
    client = client_with(response(raw, findings=findings, observations=observations, cautions=cautions, months=months, duration_quote=quote))
    result = analyze_chat({"message": message, "consent": True, "analysis_mode": "legacy",
                           "update_kind": kind, "attachments": attachments or []},
                          lambda: client, previous=previous)
    return result, client


class ArithmeticTest(unittest.TestCase):
    def test_decimal_rounding_and_allowed_operators(self):
        value, _ = calculate("p * max(m - 1, 0)", {"p": number("p", "0.1"), "m": number("m", 4, unit="months")})
        self.assertEqual(value, Decimal("0.3"))

    def test_untrusted_expression_is_never_executable(self):
        for expression in ("__import__('os').system('echo unsafe')", "p.__class__", "p[0]", "p**2", "sum([p])", "p*99", "[p for x in y]", "p/0", "p+m", "p*p", "p + missing", "ceil(p)"):
            with self.subTest(expression=expression), self.assertRaises(PlanError):
                calculate(expression, {"p": number("p", 9), "m": number("m", 3, unit="months")})


class CostFlowTest(unittest.TestCase):
    def test_tiered_price_without_cancellation_fields(self):
        with patch("subscription.estimate", side_effect=AssertionError("new flow must not call the monthly calculator")):
            result, client = submit(tier_plan())
        self.assertEqual(result.answer["estimate"]["amount"], "102.00 元")
        self.assertEqual([row["amount"] for row in result.answer["estimate"]["lines"]], ["27.00 元", "75.00 元"])
        self.assertEqual(result.answer["cost_questions"], [])
        self.assertEqual(result.answer["estimate"]["coverage"], "complete")
        client.create.assert_called_once()  # Calculation does not add an API call.
        self.assertEqual(result.context["analysis_mode"], "legacy")
        self.assertNotIn("calculation", client.create.call_args.kwargs["text"]["format"]["schema"]["required"])

    def test_staged_prices_are_no_longer_a_standalone_warning(self):
        result, _ = submit(tier_plan(), cautions=[{**reference(TIERS), "kind": "tiered_pricing"}])
        self.assertTrue(any(c["kind"] == "tiered_pricing" for c in result.context["cautions"]))
        self.assertEqual(result.answer["estimate"]["amount"], "102.00 元")
        self.assertFalse(any(c["kind"] == "tiered_pricing" for c in result.answer["cautions"]))

    def test_known_additional_charge_and_unknown_additional_charge(self):
        text = "月费25元，另收服务费5元。"
        raw = plan([number("p", 25, text), number("fee", 5, text)], [("月费", "p"), ("服务费", "fee")], text, months=1)
        result, _ = submit(raw, "按1个月算。" + text, months=1, cautions=[{**reference(text), "kind": "extra_fee"}])
        self.assertEqual(result.answer["estimate"]["amount"], "30.00 元")
        self.assertEqual(result.answer["estimate"]["coverage"], "complete")
        text = "月费25元，另收服务费，金额未定。"
        raw = plan([number("p", 25, text)], [("月费", "p")], text, months=1)
        result, _ = submit(raw, "按1个月算。" + text, months=1, cautions=[{**reference(text), "kind": "extra_fee"}])
        self.assertEqual(result.answer["estimate"]["amount"], "25.00 元")
        self.assertEqual(result.answer["estimate"]["coverage"], "subtotal")

    def test_price_floor_is_not_an_unconditional_total(self):
        text = "每月低至9元。"
        raw = plan([number("p", 9, text)], [("月费", "p")], text, months=1)
        result, _ = submit(raw, "按1个月算。" + text, months=1)
        self.assertEqual(result.answer["estimate"]["coverage"], "conditional")

    def test_explicit_missing_plan_never_falls_back_to_monthly_formula(self):
        from test_agent import COMPLETE_TERMS, OFFER, TERMS
        result, _ = submit(None, "按3个月算。" + OFFER + TERMS, months=3, findings=COMPLETE_TERMS)
        self.assertIsNone(result.answer["estimate"])
        self.assertEqual(result.context["cost_plan"]["status"], "missing")

    def test_single_nonrenewing_purchase(self):
        text = "单月10元，不自动续费。"
        raw = plan([number("price", 10, text)], [("单月购买", "price")], text, months=1)
        result, _ = submit(raw, "按1个月算。" + text, months=1)
        self.assertEqual(result.answer["estimate"]["amount"], "10.00 元")

    def test_introductory_month_and_minimum_commitment(self):
        text = "首月1元，之后每月25元，最低付费6个月。"
        inputs = [number("first", 1, text), number("renewal", 25, text), number("minimum", 6, text, unit="months"),
                  number("months", 1, unit="months", origin="duration")]
        raw = plan(inputs, [("承诺期费用", "first + renewal * (max(months, minimum) - 1)")], text, purpose="minimum_commitment", months=1)
        result, _ = submit(raw, "按1个月算。" + text, months=1)
        self.assertEqual(result.answer["estimate"]["amount"], "126.00 元")
        self.assertEqual(result.answer["estimate"]["purpose"], "minimum_commitment")

    def test_entitlement_duration_is_not_commitment(self):
        text = "单月10元，赠送会员权益有效期6个月。"
        raw = plan([number("price", 10, text)], [("费用", "price")], text, purpose="minimum_commitment", months=1)
        result, _ = submit(raw, "按1个月算。" + text, months=1)
        self.assertIsNone(result.answer["estimate"])
        self.assertIn("会员有效期", str(result.answer["cost_questions"]))

    def test_annual_cash_and_amortization_are_distinct(self):
        raw = plan([number("annual", 120, ANNUAL)], [("年付", "annual")], ANNUAL, purpose="cash_due", months=3)
        result, _ = submit(raw, "按3个月算。实际要支付多少？" + ANNUAL, months=3)
        self.assertEqual(result.answer["estimate"]["amount"], "120.00 元")
        raw["purpose"] = "amortized"
        raw["inputs"] += [number("year", 12, ANNUAL, unit="months"), number("months", 3, unit="months", origin="duration")]
        raw["lines"][0]["expression"] = "annual * months / year"
        result, _ = submit(raw, "按3个月算。请给摊销成本。" + ANNUAL, months=3)
        self.assertEqual(result.answer["estimate"]["amount"], "30.00 元")
        self.assertIn("不是实际扣款", result.answer["estimate"]["title"])

    def test_cash_due_can_be_answered_without_usage_months(self):
        raw = plan([number("annual", 120, ANNUAL)], [("年付", "annual")], ANNUAL, purpose="cash_due", months=None)
        result, _ = submit(raw, "购买一次要支付多少钱？" + ANNUAL, months=None)
        self.assertEqual(result.answer["estimate"]["amount"], "120.00 元")

    def test_partial_annual_fee_cannot_be_presented_as_cash_without_proration_rule(self):
        raw = plan([number("annual", 120, ANNUAL), number("year", 12, ANNUAL, unit="months"),
                    number("months", 3, unit="months", origin="duration")], [("本次付费", "annual*months/year")],
                   ANNUAL, purpose="cash_due", months=3)
        result, _ = submit(raw, "按3个月算。" + ANNUAL, months=3)
        self.assertIsNone(result.answer["estimate"])
        self.assertIn("摊销", str(result.answer["cost_questions"]))

    def test_unknown_fee_only_yields_known_subtotal(self):
        raw = tier_plan()
        raw["coverage"], raw["unknowns"] = "subtotal", ["税费金额未提供。"]
        result, _ = submit(raw)
        self.assertEqual(result.answer["estimate"]["amount"], "102.00 元")
        self.assertEqual(result.answer["estimate"]["coverage"], "subtotal")

    def test_eligibility_is_conditional_even_after_text_recognition(self):
        text = "仅限学生每月9元。"
        raw = plan([number("price", 9, text), number("months", 1, unit="months", origin="duration")],
                   [("月费", "price * months")], text, months=1)
        result, _ = submit(raw, "按1个月算。" + text, months=1)
        self.assertEqual(result.answer["estimate"]["coverage"], "conditional")

    def test_foreign_currency_and_seat_assumption(self):
        text = "Each seat costs USD 20 per month."
        raw = plan([number("price", 20, text), number("seats", 3, "使用3个席位", origin="user", unit="count"),
                    number("months", 2, unit="months", origin="duration")],
                   [("席位订阅", "price * seats * months")], text, currency="USD", months=2)
        result, _ = submit(raw, "按2个月算。使用3个席位。" + text, months=2)
        self.assertEqual(result.answer["estimate"]["amount"], "120.00 USD")
        self.assertEqual(result.answer["estimate"]["coverage"], "conditional")

    def test_mixed_currency_wrong_number_and_invented_quote_rejected(self):
        for change in ("currency", "value", "quote", "expression", "unit"):
            raw = tier_plan()
            if change == "currency": raw["currency"] = "USD"
            elif change == "value": raw["inputs"][0]["value"] = "90"
            elif change == "quote": raw["inputs"][0]["evidence"][0]["quote"] = "首月9元"
            elif change == "unit": raw["inputs"][0]["unit"] = "months"
            else: raw["lines"][0]["expression"] = "early * 100"
            with self.subTest(change=change):
                result, _ = submit(raw)
                self.assertIsNone(result.answer["estimate"])
                self.assertEqual(result.context["cost_plan"]["status"], "rejected")

    def test_malformed_model_plan_is_contained(self):
        for raw in ([], {"purpose": []}, {"purpose": "period_cost", "currency": []}):
            with self.subTest(raw=raw):
                result, _ = submit(raw)
                self.assertIsNone(result.answer["estimate"])

    def test_mismatched_period_and_conflicting_request_do_not_calculate(self):
        raw = tier_plan()
        raw["horizon_months"] = 5
        result, _ = submit(raw)
        self.assertIsNone(result.answer["estimate"])
        raw = tier_plan()
        result, _ = submit(raw, "按3个月或6个月算。" + TIERS)
        self.assertIsNone(result.answer["estimate"])

    def test_closing_renewal_does_not_create_zero_balance(self):
        text = "自动续费已关闭。服务下月免费。"
        raw = plan([number("free", 0, text)], [("剩余", "free")], text, purpose="remaining_due", months=None)
        result, _ = submit(raw, text, months=None)
        self.assertIsNone(result.answer["estimate"])
        self.assertIn("付款义务", str(result.answer["cost_questions"]))

    def test_remaining_bill_and_separate_account_state(self):
        text = "自动续费已关闭。仍需支付剩余2个月费用，共50元。"
        raw = plan([number("due", 50, text)], [("未付账单", "due")], text, purpose="remaining_due", months=None)
        observation = finding("obligation", "remaining", "仍需支付剩余2个月费用，共50元。")
        result, _ = submit(raw, text, months=None, observations=[observation])
        self.assertEqual(result.answer["estimate"]["amount"], "50.00 元")

    def test_image_plan_waits_for_confirmation_then_recomputes_locally(self):
        result, client = submit(tier_plan(source="F1"), "按6个月算。", attachments=[upload("public-test.png", PNG)])
        self.assertIsNone(result.answer["estimate"])
        self.assertEqual(result.pending_estimate["amount"], "102.00 元")
        reviews = result.answer["reviews"]
        self.assertTrue(reviews)
        revised = apply_review(result.context, [{"evidence_id": row["evidence_id"], "action": "confirm"} for row in reviews])
        self.assertEqual(render_context(revised)[0]["estimate"]["amount"], "102.00 元")
        client.create.assert_called_once()

    def test_history_references_and_duration_update(self):
        first, _ = submit(tier_plan())
        source_id = first.context["cost_evidence"][0][2]["id"]
        raw = tier_plan()
        raw["rules"] = [reference("", identifier=source_id)]
        for item in raw["inputs"]:
            if item["origin"] != "duration": item["evidence"] = [reference("", identifier=source_id)]
            else: item["value"] = "4"
        raw["horizon_months"] = 4
        second, client = submit(raw, "按4个月算。", months=4, previous=first.context)
        self.assertEqual(second.answer["estimate"]["amount"], "52.00 元")
        self.assertIn(source_id, str(client.create.call_args.kwargs["input"]))
        self.assertIn("计算依据", summary_for_model(second.context))
        switched, _ = submit(raw, "按4个月算。", months=4, previous=first.context, kind="new_task")
        self.assertIsNone(switched.answer["estimate"])

    def test_non_cost_turn_or_invalid_plan_retains_evidence_but_not_old_total(self):
        first, _ = submit(tier_plan())
        identifier = first.context["cost_evidence"][0][2]["id"]
        for next_plan in (None, {"purpose": []}):
            with self.subTest(next_plan=next_plan):
                middle, _ = submit(next_plan, "再说说取消方式。", previous=first.context, months=None)
                self.assertIsNone(middle.answer["estimate"])
                self.assertIn(identifier, str(summary_for_model(middle.context)))
                self.assertEqual(summary_for_model(middle.context)["费用计算口径"], "period_cost")
                raw = tier_plan()
                raw["rules"] = [reference("", identifier=identifier)]
                for item in raw["inputs"]:
                    if item["origin"] != "duration": item["evidence"] = [reference("", identifier=identifier)]
                after, _ = submit(raw, "回到费用问题，按6个月算。", previous=middle.context)
                self.assertEqual(after.answer["estimate"]["amount"], "102.00 元")

    def test_price_selection_invalidates_old_plan_and_followup_uses_new_value(self):
        text = "每月25元。"
        raw = plan([number("p", 25, text), number("months", 2, unit="months", origin="duration")], [("月费", "p * months")], text, months=2)
        first, _ = submit(raw, "按2个月算。" + text, months=2, findings=[finding("renewal_price", "2500", text)])
        old_source = first.context["cost_evidence"][0][2]["id"]
        stale = deepcopy(raw)
        stale["rules"] = [reference("", identifier=old_source)]
        stale["inputs"][0]["evidence"] = [reference("", identifier=old_source)]
        second, _ = submit(stale, "更正：每月20元。", months=2, previous=first.context, kind="correction", findings=[finding("renewal_price", "2000", "每月20元。")])
        self.assertIsNone(second.answer["estimate"])
        selection = next(row for row in second.answer["reviews"] if row["field"] == "renewal_price" and "20.00" in row["value"])
        revised = apply_review(second.context, [{"evidence_id": selection["evidence_id"], "action": "replace"}])
        self.assertIsNone(render_context(revised)[0]["estimate"])
        self.assertNotIn(old_source, str(summary_for_model(revised)))
        fresh = deepcopy(raw)
        fresh["rules"] = [reference("", identifier=selection["evidence_id"])]
        fresh["inputs"][0].update(value="20", evidence=[reference("", identifier=selection["evidence_id"])])
        third, _ = submit(fresh, "继续计算。", months=2, previous=revised)
        self.assertEqual(third.answer["estimate"]["amount"], "40.00 元")

    def test_currency_rounding_is_explicit_and_sum_matches_rows(self):
        text = "费用0.10元，分摊3个月。"
        raw = plan([number("p", "0.10", text), number("n", 3, text, unit="months")],
                   [("摊销", "p / n")], text, months=1, purpose="amortized")
        result, _ = submit(raw, "按1个月算。请摊销。" + text, months=1)
        self.assertEqual(result.answer["estimate"]["amount"], "0.03 元")

    def test_web_plan_can_use_current_user_assumption_and_public_evidence(self):
        initial = response(None, months=6, duration_quote="按6个月算", allow_web=True)
        client = client_with(initial, response(tier_plan(source="W1")))
        web = Mock(return_value={"status": "complete", "pages": [{"url": "https://example.org/terms",
            "title": "模拟分阶段价格", "text": TIERS}], "results": []})
        result = analyze_chat({"consent": True, "analysis_mode": "legacy", "message": "按6个月算。https://example.org/terms"},
                              lambda: client, web_search=web)
        self.assertEqual(client.create.call_count, 2)
        self.assertEqual(result.pending_estimate["amount"], "102.00 元")
        self.assertIn("计划使用月数", str(client.create.call_args.kwargs["input"]))
        self.assertEqual(result.answer["reviews"][0]["evidence"]["url"], "https://example.org/terms")
        context = apply_review(result.context, [{"evidence_id": row["evidence_id"], "action": "confirm"} for row in result.answer["reviews"]])
        self.assertEqual(render_context(context)[0]["estimate"]["amount"], "102.00 元")

    def test_credit_requires_explicit_evidence(self):
        text = "单月25元，优惠券抵扣5元。"
        raw = plan([number("price", 25, text), number("credit", 5, text)],
                   [("月费", "price"), ("优惠券", "credit")], text, months=1)
        raw["lines"][1]["kind"] = "credit"
        result, _ = submit(raw, "按1个月算。" + text, months=1)
        self.assertEqual(result.answer["estimate"]["amount"], "20.00 元")
        self.assertEqual(result.answer["estimate"]["lines"][1]["amount"], "-5.00 元")
        text = "单月25元，其他报价5元。"
        raw["rules"] = [reference(text)]
        for item in raw["inputs"]: item["evidence"] = [reference(text)]
        result, _ = submit(raw, "按1个月算。" + text, months=1)
        self.assertIsNone(result.answer["estimate"])

    def test_json_roundtrip_restores_plan_and_confirmation(self):
        first, _ = submit(tier_plan(source="F1"), "按6个月算。", attachments=[upload("public-test.png", PNG)])
        restored = json.loads(json.dumps(first.context, ensure_ascii=False))
        self.assertEqual(render_context(restored)[1]["amount"], "102.00 元")
        restored = apply_review(restored, [{"evidence_id": r["evidence_id"], "action": "confirm"} for r in first.answer["reviews"]])
        self.assertEqual(render_context(restored)[0]["estimate"]["amount"], "102.00 元")


class WriterCostTest(unittest.TestCase):
    def test_writer_receives_verified_plan_and_cites_its_evidence(self):
        result, _ = submit(tier_plan())
        refs = evidence_registry(result.answer)
        self.assertTrue(refs)
        reply = {"paragraphs": [{"text": "6个月按所列条件合计102元。", "citations": list(refs)}], "follow_up": ""}
        client = client_with({"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(reply, ensure_ascii=False)}]}]})
        compose_answer(client, "按6个月算", result.answer, result.context)
        self.assertEqual(result.answer["reply"]["status"], "complete")
        request = json.loads(client.create.call_args.kwargs["input"][0]["content"][0]["text"])
        self.assertEqual(request["calculation"]["amount"], "102.00 元")

    def test_writer_cannot_promote_subtotal_or_invent_total_in_notes(self):
        raw = tier_plan()
        raw["coverage"], raw["unknowns"] = "subtotal", ["税费尚无依据。"]
        result, _ = submit(raw)
        # Also protect the writer when reading older stored display notes.
        result.answer["estimate"]["notes"].append("未经核实的旧说明：999元。")
        registry = evidence_registry(result.answer)
        for text in ("总费用确定为102元。", "已知费用小计999元。"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                validate_reply({"paragraphs": [{"text": text, "citations": list(registry)}]}, registry, "zh-CN", result.answer)
        validate_reply({"paragraphs": [{"text": "已知费用小计102元，税费尚未明确。", "citations": list(registry)}]}, registry, "zh-CN", result.answer)

    def test_unbacked_price_in_display_notes_is_rejected_before_render(self):
        raw = tier_plan()
        raw["unknowns"] = ["可能还收999元。"]
        result, _ = submit(raw)
        self.assertIsNone(result.answer["estimate"])
        self.assertIn("没有引用依据", str(result.answer["cost_questions"]))

    def test_amortization_requires_explicit_label(self):
        raw = plan([number("annual", 120, ANNUAL), number("year", 12, ANNUAL, unit="months"),
                    number("months", 3, unit="months", origin="duration")], [("摊销", "annual*months/year")], ANNUAL,
                   purpose="amortized", months=3)
        result, _ = submit(raw, "按3个月算。摊销多少？" + ANNUAL, months=3)
        registry = evidence_registry(result.answer)
        with self.assertRaises(ValueError):
            validate_reply({"paragraphs": [{"text": "购买只需要支付30元。", "citations": list(registry)}]}, registry, "zh-CN", result.answer)


if __name__ == "__main__":
    unittest.main()
