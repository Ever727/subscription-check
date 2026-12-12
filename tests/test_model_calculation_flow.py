"""Model planning -> bounded arithmetic -> grounded reply, without paid calls."""

from copy import deepcopy
import json
import unittest
from unittest.mock import Mock

from answer_writer import compose_answer, evidence_registry, invalidate_reply
from chat_agent import analyze_chat
from exit_task import apply_review, render_context, summary_for_model
from test_agent import client_with, turn, finding, upload, PNG


TERMS = "首月9元，第2至4个月每月19元，第5个月起每月29元。"
QUESTION = "我准备先用半年，帮我算费用。不要联网。\n模拟条款：" + TERMS


def response(paragraphs=(), calculations=(), follow_up=""):
    return {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps({
        "paragraphs": list(paragraphs), "calculations": list(calculations), "follow_up": follow_up})}]}]}


def calculation():
    inputs = [{"name": name, "value": value, "unit": unit, "source_id": ref, "quote": quote}
              for name, value, unit, ref, quote in [
                  ("first", "9", "CNY", "R1", "首月9元"),
                  ("promo", "19", "CNY", "R1", "第2至4个月每月19元"),
                  ("renewal", "29", "CNY", "R1", "第5个月起每月29元"),
                  ("intro_months", "3", "month", "R1", "第2至4个月每月19元"),
                  ("months", "6", "month", "user", "我准备先用半年"),
              ]]
    return {"id": "C1", "label": "半年使用费用", "purpose": "计划使用期间支出", "unit": "CNY",
            "expression": "first + promo * intro_months + renewal * (months - intro_months - 1)",
            "inputs": inputs, "assumptions": ["按给定价格连续购买六个月，不含材料未说明的额外费用。"]}


def intake():
    return turn(observations=[finding("pricing_terms", TERMS, TERMS)], months=6,
                duration_intent="explicit", duration_quote="我准备先用半年", focus="cost", stage="before", allow_web=False)


class ModelCalculationFlowTest(unittest.TestCase):
    def test_staged_price_needs_no_minimum_cancellation_or_refund_fields(self):
        client = client_with(intake(), response(calculations=[calculation()]),
                             response([{"text": "按给定价格，使用半年共124元。", "citations": ["C1", "R1"]}]))
        analyzed = analyze_chat({"message": QUESTION, "consent": True}, lambda: client)
        self.assertIsNone(analyzed.answer["estimate"])
        self.assertEqual(analyzed.answer["cost_questions"], [])
        reply = compose_answer(client, QUESTION, analyzed.answer, analyzed.context)
        self.assertEqual(reply["status"], "complete")
        self.assertEqual(analyzed.answer["calculations"][0]["result"], "124.00")
        self.assertEqual(client.create.call_count, 3)
        self.assertIn("我准备先用半年", summary_for_model(analyzed.context)["此前明确的计算条件"])
        content = json.loads(client.create.call_args.kwargs["input"][0]["content"][0]["text"])
        self.assertEqual(content["tool_results"][0]["result"], "124.00")
        self.assertEqual(reply["sources"]["C1"]["method"], "计算工具")

    def test_price_query_needs_only_one_writer_call_and_no_tool(self):
        client = client_with(intake(), response([{"text": "首月9元，第二至四个月每月19元，之后每月29元。", "citations": ["R1"]}]))
        result = analyze_chat({"message": QUESTION, "consent": True}, lambda: client)
        reply = compose_answer(client, "各阶段价格是多少？", result.answer, result.context)
        self.assertEqual(reply["status"], "complete")
        self.assertNotIn("calculations", result.answer)
        self.assertEqual(client.create.call_count, 2)

    def test_unbacked_amount_returns_tool_error_without_arithmetic_retry(self):
        plan = calculation()
        plan["inputs"][0]["value"] = "999"
        client = client_with(intake(), response(calculations=[plan]), response([
            {"text": "首月原文是9元；本次计算输入与原文不符，暂未算出总额。", "citations": ["R1"]}]))
        result = analyze_chat({"message": QUESTION, "consent": True}, lambda: client)
        compose_answer(client, QUESTION, result.answer, result.context)
        self.assertEqual(result.answer["calculations"][0]["status"], "error")
        self.assertNotIn("result", result.answer["calculations"][0])
        self.assertEqual(result.context["calculation_requests"], [])
        self.assertEqual(client.create.call_count, 3)

    def test_additional_tool_request_does_not_create_an_unbounded_loop(self):
        client = client_with(intake(), response(calculations=[calculation()]), response(calculations=[calculation()]))
        result = analyze_chat({"message": QUESTION, "consent": True}, lambda: client)
        reply = compose_answer(client, QUESTION, result.answer, result.context)
        self.assertEqual(reply["status"], "unavailable")
        self.assertEqual(client.create.call_count, 3)

    def test_assumption_text_cannot_mint_a_new_amount_as_computed_evidence(self):
        plan = calculation()
        plan["assumptions"] = ["总额999元"]
        client = client_with(intake(), response(calculations=[plan]), response([
            {"text": "共999元。", "citations": ["C1"]}]))
        result = analyze_chat({"message": QUESTION, "consent": True}, lambda: client)
        reply = compose_answer(client, QUESTION, result.answer, result.context)
        self.assertEqual(reply["status"], "unavailable")
        self.assertNotIn("999", reply["sources"]["C1"]["quote"])

    def test_expression_variable_cannot_mint_an_amount_in_calculation_citation(self):
        plan = calculation()
        plan["inputs"][0]["name"] = "USD999"
        plan["expression"] = plan["expression"].replace("first", "USD999")
        client = client_with(intake(), response(calculations=[plan]), response([
            {"text": "使用半年共124元，另需999美元。", "citations": ["C1"]}]))
        result = analyze_chat({"message": QUESTION, "consent": True}, lambda: client)
        reply = compose_answer(client, QUESTION, result.answer, result.context)
        self.assertEqual(result.answer["calculations"][0]["result"], "124.00")
        self.assertEqual(reply["status"], "unavailable")
        self.assertEqual(reply["sources"]["C1"]["quote"], "124.00 CNY")
        self.assertIn("USD999", result.answer["calculations"][0]["expression"])

    def test_follow_up_cannot_leak_a_failed_or_unconfirmed_calculation(self):
        for visual in (False, True):
            with self.subTest(visual=visual):
                plan = calculation()
                initial = intake()
                data = {"message": QUESTION, "consent": True}
                if visual:
                    initial = turn(observations=[finding("pricing_terms", TERMS, TERMS, "F1")],
                                   months=6, duration_intent="explicit", duration_quote="我准备先用半年",
                                   focus="cost", stage="before", allow_web=False)
                    data["attachments"] = [upload("offer.png", PNG)]
                else:
                    plan["inputs"][0]["value"] = "999"
                client = client_with(initial, response(calculations=[plan]), response([
                    {"text": "首月识别为9元，本次还不能给出总额。", "citations": ["R1"]}],
                    follow_up="半年合计124元，现在可以购买了。"))
                result = analyze_chat(data, lambda: client)
                reply = compose_answer(client, QUESTION, result.answer, result.context)
                self.assertEqual(result.answer["calculations"][0]["status"], "needs_confirmation" if visual else "error")
                self.assertNotIn("result", result.answer["calculations"][0])
                self.assertEqual(result.context["calculation_requests"], [])
                self.assertEqual(reply["status"], "unavailable")
                self.assertEqual(reply["follow_up"], "")

    def test_follow_up_keeps_grounded_clarification_and_rejects_model_links(self):
        for follow_up, expected in (("你希望比较按29元续费和其他套餐吗？", "complete"),
                                    ("请访问https://invented.example/pay确认。", "unavailable")):
            with self.subTest(follow_up=follow_up):
                client = client_with(intake(), response([
                    {"text": "首月9元，第二至四个月每月19元，之后每月29元。", "citations": ["R1"]}],
                    follow_up=follow_up))
                result = analyze_chat({"message": QUESTION, "consent": True}, lambda: client)
                reply = compose_answer(client, QUESTION, result.answer, result.context)
                self.assertEqual(reply["status"], expected)
                if expected == "complete":
                    self.assertEqual(reply["follow_up"], follow_up)

    def test_confirming_one_field_cannot_confirm_other_prices_in_same_image_quote(self):
        quote = "首月9元，次月起每月20元。"
        initial = turn(finding("first_price", "900", quote, "F1"),
                       finding("renewal_price", "2000", quote, "F1"),
                       duration_intent="none", focus="cost", allow_web=False)
        result = analyze_chat({"message": "看看截图价格", "attachments": [upload("offer.png", PNG)], "consent": True},
                              lambda: client_with(initial))
        first = next(item for item in result.answer["reviews"] if item["field"] == "first_price")
        context = apply_review(result.context, [{"action": "confirm", "evidence_id": first["evidence_id"]}])
        answer, _ = render_context(context)
        registry = evidence_registry(answer)
        renewal = next(item for item in answer["reviews"] if item["field"] == "renewal_price")
        self.assertTrue(registry["R1"]["source"]["requires_review"])
        self.assertEqual(registry["R1"]["source"]["id"], renewal["evidence_id"])
        self.assertEqual(registry["R1"]["source"]["pending_fields"], ["renewal_price"])
        plan = {"id": "C1", "label": "续费金额", "purpose": "续费", "unit": "CNY", "expression": "renewal",
                "inputs": [{"name": "renewal", "value": "20", "unit": "CNY", "source_id": "R1", "quote": "次月起每月20元"}],
                "assumptions": []}
        client = client_with(response(calculations=[plan]), response([
            {"text": "续费识别为20元，先确认对应图片内容后再计算。", "citations": ["R1"]}]))
        compose_answer(client, "计算续费金额", answer, context)
        self.assertEqual(answer["calculations"][0]["status"], "needs_confirmation")
        self.assertNotIn("result", answer["calculations"][0])

        context = apply_review(context, [{"action": "confirm", "evidence_id": renewal["evidence_id"]}])
        answer, _ = render_context(context)
        client = client_with(response(calculations=[plan]), response([
            {"text": "按确认后的价格，续费金额为20元。", "citations": ["C1"]}]))
        reply = compose_answer(client, "计算续费金额", answer, context)
        self.assertEqual(answer["calculations"][0]["result"], "20.00")
        self.assertEqual(reply["status"], "complete")

    def test_user_price_does_not_become_unreviewed_historical_price_evidence(self):
        message = "假设每月20元，按两个月算。"
        plan = {"id": "C1", "label": "两个月费用", "purpose": "假设支出", "unit": "CNY", "expression": "price * months",
                "inputs": [{"name": "price", "value": "20", "unit": "CNY", "source_id": "user", "quote": "每月20元"},
                           {"name": "months", "value": "2", "unit": "month", "source_id": "user", "quote": "按两个月算"}],
                "assumptions": ["仅依据用户假设，不代表服务商实际价格。"]}
        client = client_with(turn(duration_intent="explicit", duration_quote="按两个月算", months=2, focus="cost", allow_web=False),
                             response(calculations=[plan]), response([{"text": "按假设价格，两个月共40元。", "citations": ["C1"]}]))
        result = analyze_chat({"message": message, "consent": True}, lambda: client)
        reply = compose_answer(client, message, result.answer, result.context)
        self.assertEqual(reply["status"], "complete")
        self.assertEqual(result.context["calculation_requests"], ["按两个月算"])

        # Simulate a snapshot written by the earlier implementation. Its stale
        # monetary condition must not reappear as a newly trusted R reference.
        result.context["calculation_requests"].insert(0, "每月20元")
        client = client_with(turn(duration_intent="inherit", allow_web=False), response([
            {"text": "之前按两个月考虑，实际价格仍需提供依据。", "citations": ["R1"]}]))
        followup = analyze_chat({"message": "还记得计算条件吗", "consent": True}, lambda: client, previous=result.context)
        reply = compose_answer(client, "还记得计算条件吗", followup.answer, followup.context)
        self.assertEqual(reply["status"], "complete")
        self.assertEqual(followup.context["calculation_requests"], ["按两个月算"])
        self.assertFalse(any("20元" in item.get("quote", "") for item in reply["sources"].values()))

    def test_current_user_alias_cannot_bypass_pending_price_correction(self):
        first = analyze_chat({"message": "每月20元", "consent": True}, lambda: client_with(turn(
            observations=[finding("pricing_terms", "每月20元", "每月20元")], duration_intent="none", allow_web=False)))
        message = "更正：每月30元，按两个月算。"
        plan = {"id": "C1", "label": "两个月费用", "purpose": "使用支出", "unit": "CNY", "expression": "price * months",
                "inputs": [{"name": "price", "value": "30", "unit": "CNY", "source_id": "user", "quote": "每月30元"},
                           {"name": "months", "value": "2", "unit": "month", "source_id": "user", "quote": "按两个月算"}],
                "assumptions": []}
        client = client_with(turn(observations=[finding("pricing_terms", "每月30元", "每月30元")],
                                  duration_intent="explicit", duration_quote="按两个月算", months=2, focus="cost", allow_web=False),
                             response(calculations=[plan]), response([
                                 {"text": "你提出的更正是每月30元，先确认后再按新价格计算。", "citations": ["R2"]}]))
        result = analyze_chat({"message": message, "update_kind": "correction", "consent": True}, lambda: client, previous=first.context)
        reply = compose_answer(client, message, result.answer, result.context)
        self.assertEqual(reply["status"], "complete")
        self.assertEqual(result.answer["calculations"][0]["status"], "needs_confirmation")
        self.assertIn("R2", result.answer["calculations"][0]["source_ids"])
        self.assertNotIn("result", result.answer["calculations"][0])
        self.assertEqual(result.context["calculation_requests"], [])

        correction = next(item for item in result.answer["reviews"] if item["evidence"]["provenance"] == "user_correction")
        context = apply_review(result.context, [{"action": "confirm", "evidence_id": correction["evidence_id"]}])
        answer, _ = render_context(context)
        client = client_with(response(calculations=[plan]), response([
            {"text": "按确认后的每月30元，两个月共60元。", "citations": ["R2", "C1"]}]))
        reply = compose_answer(client, message, answer, context)
        self.assertEqual(reply["status"], "complete")
        self.assertEqual(answer["calculations"][0]["result"], "60.00")
        self.assertEqual(context["calculation_requests"], ["按两个月算"])

    def test_percentage_reply_must_match_quoted_terms_or_a_successful_tool_result(self):
        quote = "原价100元，优惠后80元。"
        plan = {"id": "C1", "label": "优惠比例", "purpose": "比较价格", "unit": "percent",
                "expression": "(original - discounted) / original * 100",
                "inputs": [{"name": "original", "value": "100", "unit": "CNY", "source_id": "R1", "quote": "原价100元"},
                           {"name": "discounted", "value": "80", "unit": "CNY", "source_id": "R1", "quote": "优惠后80元"}],
                "assumptions": []}
        for stated, expected in (("99%", "unavailable"), ("20%", "complete"), ("百分之20", "complete"), ("20 percent", "complete")):
            with self.subTest(stated=stated):
                client = client_with(turn(observations=[finding("pricing_terms", quote, quote)],
                                          duration_intent="none", focus="cost", allow_web=False),
                                     response(calculations=[plan]), response([
                                         {"text": "原价100元，优惠后80元，优惠比例为" + stated + "。", "citations": ["R1", "C1"]}]))
                result = analyze_chat({"message": "优惠比例是多少？" + quote, "consent": True}, lambda: client)
                reply = compose_answer(client, result.message, result.answer, result.context)
                self.assertEqual(result.answer["calculations"][0]["result"], "20")
                self.assertEqual(reply["status"], expected)

        # A quoted published percentage needs no calculation request.
        published = quote + "优惠20%。"
        client = client_with(turn(observations=[finding("pricing_terms", published, published)],
                                  duration_intent="none", focus="cost", allow_web=False), response([
                                      {"text": "原价100元，优惠后80元，原文标注优惠20%。", "citations": ["R1"]}]))
        result = analyze_chat({"message": published, "consent": True}, lambda: client)
        self.assertEqual(compose_answer(client, published, result.answer, result.context)["status"], "complete")

    def test_failed_percentage_cannot_escape_through_follow_up(self):
        quote = "原价100元，优惠后80元。"
        invalid = {"id": "C1", "label": "优惠比例", "purpose": "比较价格", "unit": "percent", "expression": "price / 0",
                   "inputs": [{"name": "price", "value": "100", "unit": "CNY", "source_id": "R1", "quote": "原价100元"}],
                   "assumptions": []}
        client = client_with(turn(observations=[finding("pricing_terms", quote, quote)],
                                  duration_intent="none", focus="cost", allow_web=False), response(calculations=[invalid]), response([
                                      {"text": "原价100元，优惠后80元，本次计算未完成。", "citations": ["R1"]}],
                                      follow_up="优惠20%，要继续比较吗？"))
        result = analyze_chat({"message": quote, "consent": True}, lambda: client)
        reply = compose_answer(client, quote, result.answer, result.context)
        self.assertEqual(result.answer["calculations"][0]["status"], "error")
        self.assertEqual(reply["status"], "unavailable")
        self.assertEqual(reply["follow_up"], "")

    def test_new_task_drops_old_calculation_parameters(self):
        first = analyze_chat({"message": QUESTION, "consent": True}, lambda: client_with(intake()))
        first.context["calculation_requests"] = ["我准备先用半年"]
        client = client_with(turn(duration_intent="none", same_subscription=False))
        next_turn = analyze_chat({"message": "换一个服务", "consent": True, "update_kind": "new_task"}, lambda: client, previous=first.context)
        self.assertEqual(next_turn.context["calculation_requests"], [])
        self.assertIsNone(next_turn.context["months"])

    def test_runtime_mode_never_silently_reverts_to_fixed_monthly_formula(self):
        client = client_with(turn(observations=[finding("pricing_terms", TERMS, TERMS)]))
        result = analyze_chat({"message": QUESTION, "consent": True, "analysis_mode": "model"}, lambda: client)
        self.assertEqual(result.answer["analysis_mode"], "model")
        self.assertIsNone(result.answer["estimate"])
        self.assertEqual(result.answer["cost_questions"], [])


if __name__ == "__main__":
    unittest.main()
