import base64
import io
import json
import os
import unittest
import zipfile
from unittest.mock import Mock, patch

from agent import confirm_estimate
from chat_agent import analyze_chat
from model_api import RESPONSES_URL


OFFER = "首月 1 元，次月起每月 25 元，连续包月。无最低订阅期限。"
TERMS = "请在下次扣费前至少 24 小时关闭自动续费。关闭后下一期不再扣费。"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtwAAAABJRU5ErkJggg==")


def upload(name, data):
    return {"name": name, "data": base64.b64encode(data).decode("ascii")}


def docx():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<document/>")
    return data.getvalue()


def finding(field, value, quote, source="T1", location=""):
    return {"field": field, "value": value, "quote": quote, "source_id": source, "location": location}


COMPLETE_TERMS = (
    finding("first_price", "100", "首月 1 元"),
    finding("renewal_price", "2500", "次月起每月 25 元"),
    finding("cycle", "按月", "连续包月"),
    finding("auto_renewal", "true", "连续包月"),
    finding("minimum", "0", "无最低订阅期限"),
    finding("cutoff", "24", "下次扣费前至少 24 小时关闭自动续费"),
    finding("after_cancel", "false", "关闭后下一期不再扣费"),
)


def extracted(*findings, cautions=(), plan=None):
    body = {"findings": findings, "cautions": cautions}
    if plan is not None:
        body["plan"] = plan
    return {
        "status": "completed",
        "output": [{
            "type": "message",
            "content": [{"type": "output_text", "text": json.dumps(body, ensure_ascii=False)}],
        }],
    }


def turn(*findings, cautions=(), **plan):
    return extracted(*findings, cautions=cautions, plan={"allow_web": True, "same_subscription": False, **plan})


def client_with(*responses):
    client = Mock()
    client.create.side_effect = responses
    return client


def fact(result, label):
    return next(item for item in result["facts"] if item["label"] == label)


class AgentTest(unittest.TestCase):
    def test_mixed_uploads_preserve_attachment_types_and_review_gate(self):
        client = client_with(turn(
            *COMPLETE_TERMS[:5],
            finding("cutoff", "24", "提前 1 天取消续费。", "F1", "底部"),
            finding("after_cancel", "false", "关闭后下一期不再扣费。", "F2", "第 2 页"),
        ))
        result = analyze_chat({
            "message": OFFER, "consent": True,
            "attachments": [
                upload("截图.png", PNG),
                upload("协议.pdf", b"%PDF-1.4\n"),
                upload("说明.docx", docx()),
                upload("条件.md", "续费说明".encode("gb18030")),
            ],
        }, lambda: client)
        parts = client.create.call_args.kwargs["input"][0]["content"]
        self.assertEqual([part["type"] for part in parts], [
            "input_text", "input_text", "input_image", "input_text", "input_file", "input_text", "input_file", "input_text",
        ])
        self.assertTrue(parts[2]["image_url"].startswith("data:image/png;base64,"))
        self.assertEqual([part["filename"] for part in parts if part["type"] == "input_file"], ["F2.pdf", "F3.docx"])
        self.assertIn("续费说明", parts[-1]["text"])
        self.assertEqual(fact(result, "取消截止时间")["status"], "review")
        self.assertEqual(fact(result, "取消后的扣费")["values"][0]["sources"][0]["location"], "第 2 页")
        self.assertIsNone(result["estimate"])
        token = result["review_token"]
        with self.assertRaises(ValueError):
            confirm_estimate({"token": token, "confirmed": False})
        with self.assertRaises(ValueError):
            confirm_estimate({"token": token + "a", "confirmed": True})
        self.assertEqual(confirm_estimate({"token": token, "confirmed": True})["estimate"]["extra_period"], "26.00 元")
        client.create.assert_called_once()

    def test_model_finds_nonstandard_price_only_with_matching_source_and_amount(self):
        line = "入会后的第一个自然月实付 ￥1,099.25。"
        client = client_with(turn(
            finding("first_price", "109925", line),
            finding("renewal_price", "3000", line),
            finding("renewal_price", "2500", "次月起 25 元。"),
            finding("cycle", "按月", line, "F5"),
        ))
        result = analyze_chat({"message": line, "consent": True}, lambda: client)
        self.assertEqual(fact(result, "首期价格")["values"][0]["text"], "1099.25 元")
        self.assertEqual(fact(result, "续费价格")["status"], "missing")
        self.assertEqual(fact(result, "计费周期")["status"], "missing")
        self.assertIsNone(result["estimate"])

    def test_model_does_not_supply_fixed_price_from_range(self):
        line = "体验期价格 ￥1～￥4。"
        client = client_with(turn(finding("first_price", "100", line)))
        result = analyze_chat({"message": line, "consent": True}, lambda: client)
        self.assertEqual(result["facts"], [])
        self.assertIsNone(result["estimate"])

    def test_disagreement_between_message_and_attachment_blocks_estimate(self):
        quote = "第二个自然月开始，每个计费月支付人民币 30 元。"
        client = client_with(turn(*COMPLETE_TERMS, finding("renewal_price", "3000", quote, "F1")))
        result = analyze_chat({
            "message": OFFER + TERMS, "consent": True, "attachments": [upload("协议.txt", quote.encode())],
        }, lambda: client)
        self.assertIsNone(result["estimate"])
        self.assertNotIn("review_token", result)
        self.assertEqual(fact(result, "续费价格")["status"], "conflict")

    def test_attachment_warning_keeps_fee_unresolved(self):
        caution = {"kind": "extra_fee", "source_id": "F1", "quote": "另收手续费 9 元。", "location": "第 1 页"}
        client = client_with(turn(*COMPLETE_TERMS, cautions=[caution]))
        result = analyze_chat({
            "message": OFFER + TERMS, "consent": True, "attachments": [upload("附件.pdf", b"%PDF-1.4\n")],
        }, lambda: client)
        self.assertIsNone(result["estimate"])
        self.assertEqual(result["cautions"][0]["evidence"]["source"], "附件.pdf")

    def test_consent_and_format_checked_before_opening_provider(self):
        client_factory = Mock()
        for payload in (
            {"message": OFFER},
            {"message": " ", "consent": True},
            {"attachments": [upload("示例.png", b"not an image")], "consent": True},
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                analyze_chat(payload, client_factory)
        client_factory.assert_not_called()

    def test_provider_transport_targets_responses_without_storing(self):
        opener = Mock()
        opener.open.return_value.__enter__ = Mock(return_value=io.BytesIO(json.dumps(turn(*COMPLETE_TERMS)).encode()))
        opener.open.return_value.__exit__ = Mock(return_value=False)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "unit-test-value", "OPENAI_MODEL": ""}), patch("model_api.build_opener", return_value=opener):
            result = analyze_chat({"message": OFFER + TERMS, "consent": True})
        request = opener.open.call_args.args[0]
        request_body = json.loads(request.data)
        self.assertEqual(request.full_url, RESPONSES_URL)
        self.assertEqual(request.get_header("Authorization"), "Bearer unit-test-value")
        self.assertIs(request_body["store"], False)
        self.assertEqual(request_body["text"]["format"]["name"], "subscription_turn")
        self.assertTrue(request_body["text"]["format"]["strict"])
        self.assertEqual(result["estimate"]["amount"], "1.00 元")


if __name__ == "__main__":
    unittest.main()
