import unittest
from unittest.mock import Mock

from agent import evidence_for, review_extraction
from chat_agent import analyze_chat
from evidence_scope import display_evidence, surrounding_quote
from exit_task import apply_review, render_context, summary_for_model
from materials import Material
from test_agent import client_with, extracted, finding, turn


TRIAL = "如果你注册了试用订阅，但不想续订，请在试用期结束前至少 24 小时取消订阅。"


class EvidenceScopeTest(unittest.TestCase):
    def test_scope_recovery_does_not_join_discontinuous_page_windows(self):
        quote = "至少 24 小时取消订阅"
        self.assertEqual(surrounding_quote("试用条款 […] " + quote, quote), quote)

    def test_cropped_trial_condition_is_restored_from_the_source_sentence(self):
        quote = "至少 24 小时取消订阅"
        for kind in ("text", "web"):
            material = Material("W1", "取消说明", kind, TRIAL)
            evidence = evidence_for(finding("cutoff", "24", quote, "W1"), {"W1": material})
            self.assertEqual(evidence["quote"], TRIAL)
            self.assertEqual(display_evidence("下次扣费前至少 24 小时", evidence, "cutoff"), TRIAL)

    def test_scope_quote_must_be_in_the_source(self):
        material = Material("T1", "条款", "text", "首月 1 元。")
        entry = {**finding("first_price", "100", "首月 1 元"), "scope_quote": "仅限学生"}
        self.assertIsNone(evidence_for(entry, {"T1": material}))

    def test_normal_paid_deadline_is_not_changed_to_trial(self):
        quote = "请在下次扣费前至少 24 小时关闭自动续费。"
        evidence = evidence_for(finding("cutoff", "24", quote), {"T1": Material("T1", "协议", "text", quote)})
        self.assertFalse(evidence.get("conditional"))
        self.assertEqual(display_evidence("下次扣费前至少 24 小时", evidence, "cutoff"), "下次扣费前至少 24 小时")

    def test_trial_scope_survives_review_context_and_followup(self):
        client = client_with(turn(finding("cutoff", "24", TRIAL), focus="cancel"), turn(focus="cancel"))
        first = analyze_chat({"message": TRIAL, "consent": True}, lambda: client)
        entry = first.context["findings"][0]
        reviewed = apply_review(first.context, [{"evidence_id": entry[2]["id"], "action": "confirm"}])
        summary = summary_for_model(reviewed)
        self.assertEqual(summary["已有依据"][0]["值"], TRIAL)
        self.assertEqual(summary["已有依据"][0]["适用条件原文"], TRIAL)
        result, _ = render_context(reviewed)
        self.assertTrue(any("试用" in text for text in result["cost_questions"]))
        self.assertEqual(result["reviews"], [])
        second = analyze_chat({"message": "继续看取消条件", "consent": True}, lambda: client, previous=reviewed)
        self.assertEqual(second.answer["facts"][0]["values"][0]["text"], TRIAL)

    def test_refund_question_has_cited_direct_answer_without_implying_account_refunded(self):
        quote = "部分购买项目可能符合退款条件。退款申请是否批准取决于审核。"
        web = Mock(return_value={"status": "complete", "results": [], "pages": [
            {"url": "https://example.org/refund", "title": "退款说明", "text": quote}]})
        client = client_with(turn(search_requested=True, service="示例视频", focus="refund"),
                             extracted(observations=[finding("refund_terms", quote, quote, "W1"),
                                                     finding("renewal_state", "closed", quote, "W1")]))
        result = analyze_chat({"message": "帮我查示例视频能否退款", "consent": True}, lambda: client, web_search=web).answer
        item = result["direct_answer"]["items"][0]
        self.assertEqual(item["field"], "refund_terms")
        self.assertEqual(item["values"][0]["text"], quote)
        self.assertEqual(item["values"][0]["sources"][0]["url"], "https://example.org/refund")
        state = next(item for item in result["task"]["items"] if item["field"] == "renewal_state")
        self.assertEqual(state["status"], "unknown")
        self.assertFalse(any("首期" in text or "最低订阅" in text for text in result["direct_answer"]["next_steps"]))

    def test_unsupported_refund_claim_is_rejected(self):
        quote = "部分购买项目可能符合退款条件。"
        client = client_with(turn(observations=[finding("refund_terms", "一定能退款", quote)], focus="refund"))
        answer = analyze_chat({"message": quote, "consent": True}, lambda: client).answer
        self.assertEqual(answer["direct_answer"]["items"], [])

    def test_explicit_search_followup_can_reuse_the_previous_link(self):
        web = Mock(return_value={"status": "no_sources", "results": [], "pages": []})
        client = client_with(turn(), turn(search_requested=True))
        first = analyze_chat({"message": "https://example.org/terms", "consent": True}, lambda: client, web_search=web)
        analyze_chat({"message": "再联网查一下", "consent": True}, lambda: client, web_search=web, previous=first.context)
        self.assertEqual(web.call_count, 2)
        self.assertEqual(web.call_args.kwargs["links"], ["https://example.org/terms"])


if __name__ == "__main__":
    unittest.main()
