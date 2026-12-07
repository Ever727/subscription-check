"""Reply grounding and language checks, using fixed responses (no network)."""

from copy import deepcopy
import json
import unittest
from unittest.mock import Mock

from answer_writer import compose_answer, evidence_registry, invalidate_reply, reply_language, validate_reply
from exit_task import review_observations, render_context
from materials import Material
from model_api import ModelError, EXTRACTION_INSTRUCTIONS, WEB_FORMAT


def policy(field, quote, scope="", source_id="W1"):
    return {"field": field, "label": field, "status": "review", "values": [{"text": quote, "sources": [{
        "source": "Example official page", "source_id": source_id, "quote": quote, "scope_quote": scope,
        "url": "https://example.org/subscription", "requires_review": True, "id": "original-evidence-id",
    }]}]}


def sample():
    return {"facts": [], "task": {"items": [
        policy("pricing_terms", "Example Plus costs $20 per month, billed monthly."),
        policy("refund_terms", "A refund may be available within seven days for unused purchases.", "Only eligible personal subscriptions.", "W2"),
    ]}, "presentation": {"focus": "overview"}, "estimate": None}


def response(paragraphs, follow_up=""):
    return {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps({
        "paragraphs": paragraphs, "follow_up": follow_up,
    })}]}]}


class AnswerWriterTest(unittest.TestCase):
    def test_model_rewrites_verified_sources_in_question_language(self):
        answer = sample()
        client = Mock()
        client.create.return_value = response([
            {"text": "Example Plus 每月 20 美元，按月付费。", "citations": ["R1"]},
            {"text": "符合资格的个人订阅购买后未使用，可在七天内申请退款，但不保证获批。", "citations": ["R2"]},
        ])
        context = {"focus": "overview", "reply_language": "en"}
        reply = compose_answer(client, "我想看一下 Example Plus 的订阅政策。", answer, context)
        self.assertEqual(reply["status"], "complete")
        self.assertEqual(reply["language"], "zh-CN")
        self.assertEqual(reply["sources"]["R2"]["scope_quote"], "Only eligible personal subscriptions.")
        content = json.loads(client.create.call_args.kwargs["input"][0]["content"][0]["text"])
        self.assertEqual([row["id"] for row in content["evidence"]], ["R1", "R2"])
        self.assertEqual(content["calculation"], None)
        self.assertNotIn("tools", client.create.call_args.kwargs)
        self.assertEqual(context["reply_language"], "zh-CN")

    def test_english_question_does_not_inherit_chinese_source_language(self):
        answer = sample()
        answer["task"]["items"] = [policy("pricing_terms", "Example Plus 每月 20 美元，按月结算。")]
        client = Mock()
        client.create.return_value = response([{"text": "Example Plus costs USD 20 per month, billed monthly.", "citations": ["R1"]}])
        self.assertEqual(compose_answer(client, "What does Example Plus cost?", answer, {"reply_language": "zh-CN"})["status"], "complete")
        self.assertEqual(answer["reply"]["language"], "en")

    def test_request_language_ignores_pasted_page_and_honors_explicit_choice(self):
        self.assertEqual(reply_language("请解释订阅政策\nEnglish page contents."), "zh-CN")
        self.assertEqual(reply_language("Please explain this policy.\n中文条款内容。"), "en")
        self.assertEqual(reply_language("What does ‘首月1元’ mean?", {"reply_language": "zh-CN"}), "en")
        self.assertEqual(reply_language("请用英文说明价格"), "en")
        self.assertEqual(reply_language("https://example.org/terms", {"reply_language": "fr"}), "fr")
        self.assertEqual(reply_language("", {"reply_language": "ja"}), "ja")

    def test_bad_citations_currency_amount_or_language_fail_without_retry(self):
        for text, refs in [
            ("每月 20 美元。", ["invented"]), ("每月 20 人民币。", ["R1"]),
            ("每月 200 美元。", ["R1"]), ("每月 20 美元。", []),
            ("Example Plus is available as a monthly subscription and it costs USD 20.", ["R1"]),
            ("适用条件原文：每月 20 美元。", ["R1"]),
        ]:
            with self.subTest(text=text):
                answer, client = sample(), Mock()
                client.create.return_value = response([{"text": text, "citations": refs}])
                reply = compose_answer(client, "多少钱？", answer, {})
                self.assertEqual(reply["status"], "unavailable")
                self.assertEqual(len(reply["sources"]), 2)
                client.create.assert_called_once()

    def test_available_price_cannot_be_replaced_by_refund_only(self):
        answer, client = sample(), Mock()
        client.create.return_value = response([{"text": "未使用的购买可能符合退款条件。", "citations": ["R2"]}])
        self.assertEqual(compose_answer(client, "介绍一下订阅政策。", answer, {})["status"], "unavailable")

    def test_duplicate_paragraphs_merge_citations_but_scopes_remain_distinct(self):
        answer = sample()
        answer["task"]["items"].append(policy("pricing_terms", "Example Plus costs $20 per month, billed monthly.", "Only for students.", "W3"))
        registry = evidence_registry(answer)
        self.assertEqual(len(registry), 3)
        payload = {"paragraphs": [
            {"text": "Example Plus 每月 20 美元。", "citations": ["R1"]},
            {"text": "Example Plus 每月 20 美元。", "citations": ["R1"]},
        ], "follow_up": ""}
        self.assertEqual(len(validate_reply(payload, registry, "zh-CN", answer)["paragraphs"]), 1)

    def test_only_program_calculations_can_introduce_totals(self):
        answer = sample()
        registry = evidence_registry(answer)
        payload = {"paragraphs": [{"text": "Example Plus 每月 20 美元，三个月 60 美元。", "citations": ["R1"]}], "follow_up": ""}
        with self.assertRaises(ValueError):
            validate_reply(payload, registry, "zh-CN", answer)

    def test_api_failure_keeps_evidence_without_claiming_completed_analysis(self):
        client = Mock()
        client.create.side_effect = ModelError("provider unavailable")
        reply = compose_answer(client, "What is the policy?", sample(), {})
        self.assertEqual(reply["status"], "unavailable")
        self.assertNotRegex(reply["paragraphs"][0]["text"], r"[\u3400-\u9fff]")
        client.create.assert_called_once()

    def test_website_only_cancellation_path_cannot_be_generalized(self):
        answer = sample()
        answer["presentation"]["focus"] = "cancel"
        answer["task"]["items"] = [policy("action", "Open Settings, then Billing, then Cancel plan.",
                                                 "如果你已在 chatgpt.com 订阅，请通过 ChatGPT 账户取消。")]
        registry = evidence_registry(answer)
        payload = {"paragraphs": [{"text": "Cancel a personal subscription under Settings, Billing, Cancel plan.",
                                   "citations": ["R1"]}], "follow_up": ""}
        with self.assertRaises(ValueError):
            validate_reply(payload, registry, "en", answer)
        payload["paragraphs"][0]["text"] = "For subscriptions purchased on the website, open Settings, then Billing, then Cancel plan."
        self.assertEqual(validate_reply(payload, registry, "en", answer)["status"], "complete")

    def test_confirmation_invalidates_old_model_text_without_a_paid_call(self):
        answer = sample()
        original = deepcopy(answer)
        original["reply"] = {"language": "zh-CN", "paragraphs": [{"text": "旧结论"}]}
        invalidate_reply(answer, original)
        self.assertEqual(answer["reply"]["status"], "outdated")
        self.assertNotIn("旧结论", str(answer["reply"]))

    def test_foreign_currency_and_annual_seat_pricing_are_preserved_as_policy(self):
        quote = "Example Business: USD 25 per seat per month, billed annually."
        material = Material("W1", "Example pricing", "web", quote, url="https://example.org/pricing")
        entries = {"observations": [{"field": "pricing_terms", "value": "25 yuan monthly", "quote": quote, "source_id": "W1"}]}
        verified = review_observations(entries, [material], [])
        self.assertEqual(verified[0][1], quote)
        result, _ = render_context({"turn": 1, "observations": verified, "focus": "overview"})
        self.assertIsNone(result["estimate"])
        self.assertEqual(result["direct_answer"]["items"][0]["field"], "pricing_terms")
        self.assertIn("pricing_terms", WEB_FORMAT["schema"]["properties"]["observations"]["items"]["properties"]["field"]["enum"])
        self.assertIn("美元", EXTRACTION_INSTRUCTIONS)


if __name__ == "__main__":
    unittest.main()
