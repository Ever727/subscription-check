"""Exercise checked chat replies with deterministic model transcripts."""
import json
import unittest

from answer_writer import compose_answer, TOOL_FORMAT
from chat_agent import analyze_chat
from test_agent import client_with, finding, turn, upload, PNG
from test_model_calculation_flow import QUESTION, intake, calculation, response


def history(client, index):
    return json.loads(client.create.call_args_list[index].kwargs["input"][0]["content"][0]["text"])


def run(message, *responses):
    client = client_with(*responses)
    result = analyze_chat({"message": message, "consent": True, "analysis_mode": "model"}, lambda: client)
    reply = compose_answer(client, message, result.answer, result.context)
    return client, result, reply


def request(identifier, label, expression, inputs, currency="CNY"):
    return {"id": identifier, "label": label, "purpose": label, "expression": expression, "unit": currency,
            "inputs": [{"name": name, "value": value, "unit": unit, "source_id": ref, "quote": quote}
                       for name, value, unit, ref, quote in inputs], "assumptions": []}


class DecisionFlowTests(unittest.TestCase):
    def test_one_correction_can_fix_an_invalid_literal(self):
        wrong = dict(calculation(), expression="9 + 19 * 3 + 29 * 2")
        client, result, reply = run(QUESTION, intake(), response(calculations=[wrong]),
            response(calculations=[calculation()]), response([{"text": "使用半年共124元。", "citations": ["C1"]}]))
        self.assertEqual(reply["status"], "complete")
        self.assertEqual(client.create.call_count, 4)
        self.assertEqual(history(client, 2)["failed_plans"], [wrong])
        self.assertTrue(history(client, 2)["repair_allowed"])
        self.assertFalse(history(client, 3)["repair_allowed"])
        self.assertEqual([r[0]["status"] for r in result.answer["calculation_attempts"]], ["error", "complete"])
        self.assertNotIn("expression", result.answer["calculation_attempts"][0][0])
        self.assertEqual(result.answer["calculations"][0]["result"], "124.00")

    def test_no_new_ids_no_overwriting_success_and_no_second_repair(self):
        wrong = dict(calculation(), expression="9 * 20", id="C2")
        for updates, count in (([calculation()], 3), ([dict(calculation(), id="C3")], 3), ([wrong], 4)):
            with self.subTest(updates=updates):
                client, result, reply = run(QUESTION, intake(), response(calculations=[calculation(), wrong]),
                    response(calculations=updates), response(calculations=[wrong]))
                self.assertEqual(reply["status"], "unavailable")
                self.assertEqual(client.create.call_count, count)
                self.assertEqual(result.answer["calculations"][0]["result"], "124.00")
                self.assertNotIn("C2", reply["sources"])

    def test_pending_image_cannot_be_skipped_in_a_repair_round(self):
        label = "半年会员99元"
        model = turn(observations=[finding("pricing_terms", label, label, "F1")], focus="cost", allow_web=False)
        message = "帮我看截图中的半年价格"
        plan = request("C1", "半年会员价", "price", [("price", "99", "CNY", "R1", label)])
        broken = dict(plan, expression="unknown", id="C2")
        client = client_with(model, response(calculations=[plan, broken]), response(calculations=[broken]))
        result = analyze_chat({"message": message, "attachments": [upload("sample.png", PNG)],
                               "consent": True, "analysis_mode": "model"}, lambda: client)
        reply = compose_answer(client, message, result.answer, result.context)
        self.assertFalse(history(client, 2)["repair_allowed"])
        self.assertEqual(client.create.call_count, 3)
        self.assertEqual(result.answer["calculations"][0]["status"], "needs_confirmation")
        self.assertNotIn("C1", reply["sources"])

    def test_first_charge_and_minimum_commitment_are_different(self):
        terms = "首月 1 元，次月起每月 25 元。最低订阅期限为 12 个月，提前关闭自动续费仍须付满 12 个月。"
        msg = "只想用一个月，首笔和最低支出各是多少？\n" + terms
        model = turn(observations=[finding("pricing_terms", terms, terms)], months=1, duration_intent="explicit",
                     duration_quote="只想用一个月", focus="cost", stage="before", allow_web=False)
        plan = request("C1", "最低承诺支出", "first + rate * (minimum - 1)", [
            ("first", "1", "CNY", "R1", "首月 1 元"), ("rate", "25", "CNY", "R1", "次月起每月 25 元"),
            ("minimum", "12", "month", "R1", "最低订阅期限为 12 个月")])
        _, result, reply = run(msg, model, response(calculations=[plan]), response([
            {"text": "首笔扣1元。", "kind": "answer", "citations": ["R1"]},
            {"text": "即使只用一个月，也要付满12个月，最低支出276元。", "kind": "risk", "citations": ["R1", "C1"]}]))
        self.assertEqual(result.answer["calculations"][0].get("result"), "276.00", result.answer["calculations"])
        self.assertEqual(reply["status"], "complete")
        self.assertEqual(reply["paragraphs"][1]["kind"], "risk")
        self.assertIn("kind", TOOL_FORMAT["schema"]["properties"]["paragraphs"]["items"]["required"])

    def test_compare_upfront_payment_to_three_monthly_payments(self):
        terms = "月付每月 25 元。年付一次支付 240 元，折合每月 20 元，不按剩余月数退款。"
        msg = "想用三个月，比较月付与年付。\n" + terms
        model = turn(observations=[finding("pricing_terms", terms, terms)], months=3, duration_intent="explicit",
                     duration_quote="想用三个月", focus="cost", stage="before", allow_web=False)
        monthly = request("C1", "月付方案支出", "rate * months", [
            ("rate", "25", "CNY", "R1", "月付每月 25 元"), ("months", "3", "month", "user", "想用三个月")])
        delta = request("C2", "差额", "annual - monthly", [
            ("annual", "240", "CNY", "R1", "年付一次支付 240 元"), ("monthly", "75", "CNY", "C1", "")])
        wrong = dict(delta, expression="annual - 75")
        client, result, reply = run(msg, model, response(calculations=[monthly, wrong]),
                                    response(calculations=[delta]), response([
            {"text": "使用三个月，月付共75元，年付要预付240元。月付少花165元。",
             "kind": "comparison", "citations": ["R1", "C1", "C2"]}]))
        self.assertEqual(history(client, 2)["failed_plans"], [wrong])
        self.assertEqual([r.get("result") for r in result.answer["calculations"]], ["75.00", "165.00"])
        self.assertEqual(reply["status"], "complete")
        self.assertEqual(reply["paragraphs"][0]["kind"], "comparison")

    def test_language_and_duration_survive_the_final_writer(self):
        terms = "The monthly plan is $20 per month."
        msg = "How much for 3 months?\n" + terms
        model = turn(observations=[finding("pricing_terms", terms, terms)], months=3, duration_intent="explicit",
                     duration_quote="for 3 months", focus="cost", stage="before", allow_web=False)
        plan = request("C1", "Total", "rate * months", [
            ("rate", "20", "USD", "R1", "$20 per month"), ("months", "3", "month", "user", "for 3 months")], "USD")
        for months, status in ((3, "complete"), (6, "unavailable")):
            _, _, reply = run(msg, model, response(calculations=[plan]), response([
                {"text": f"At $20 per month, your total for {months} months is $60.", "citations": ["R1", "C1"]}]))
            self.assertEqual(reply["status"], status, reply)

    def test_direct_quote_cannot_turn_annual_equivalent_into_monthly_payment(self):
        terms = "年付一次支付240元，折合每月20元。"
        model = turn(observations=[finding("pricing_terms", terms, terms)], focus="cost", allow_web=False)
        for sentence, status in (("这个方案每月扣款20元。", "unavailable"), ("实际支付240元，折合每月20元。", "complete")):
            client, _, reply = run("怎么收费？" + terms, model, response([{"text": sentence, "citations": ["R1"]}]))
            self.assertEqual(reply["status"], status)
            self.assertEqual(client.create.call_count, 2)

    def test_wrong_region_cannot_be_used_as_an_answer(self):
        client = client_with()
        reply = compose_answer(client, "查一下香港的月费", {"search": {"status": "complete", "analysis": {"status": "scope_mismatch"}}},
                               {"analysis_mode": "model"})
        self.assertIn("地区或购买渠道不符", reply["paragraphs"][0]["text"])
        client.create.assert_not_called()
