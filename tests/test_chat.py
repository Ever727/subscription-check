import json
import os
import unittest
from unittest.mock import Mock, patch

from chat_agent import analyze_chat
from model_api import ModelError
from test_agent import COMPLETE_TERMS, OFFER, PNG, TERMS, client_with, extracted, finding, turn, upload


def cited_excerpt(quote, url):
    text = f"「{quote}」 [官方说明]({url})"
    return {
        "output": [
            {"type": "web_search_call", "status": "completed", "action": {"type": "open_page", "url": url}},
            {"type": "message", "content": [{
                "type": "output_text", "text": text,
                "annotations": [{
                    "type": "url_citation", "url": url, "title": "官方说明",
                    "start_index": text.index("["), "end_index": len(text),
                }],
            }]},
        ],
    }


def submit(client, message="", *, previous=None, web_search=None, **kwargs):
    return analyze_chat({"message": message, "consent": True, **kwargs}, lambda: client, previous=previous,
                        web_search=web_search)


class ChatTest(unittest.TestCase):
    def test_pasted_text_needs_no_context_or_web_request(self):
        client = client_with(turn(*COMPLETE_TERMS))
        result = submit(client, OFFER + TERMS).answer
        client.create.assert_called_once()
        self.assertNotIn("tools", client.create.call_args.kwargs)
        self.assertNotIn("search", result)
        self.assertFalse(result["duration_explicit"])
        self.assertEqual(result["estimate"]["amount"], "1.00 元")

    def test_attachment_only_can_be_analyzed_and_reviewed(self):
        entries = [{**entry, "source_id": "F1"} for entry in COMPLETE_TERMS]
        client = client_with(turn(*entries))
        analyzed = submit(client, attachments=[upload("条款截图.png", PNG)])
        result = analyzed.answer
        first_request = client.create.call_args.kwargs["input"][0]["content"]
        self.assertIn("input_image", [part["type"] for part in first_request])
        self.assertIsNone(result["estimate"])
        self.assertEqual(result["facts"][0]["values"][0]["sources"][0]["turn"], 1)
        self.assertTrue(result["needs_review"])
        self.assertEqual(analyzed.pending_estimate["amount"], "1.00 元")

    def test_pasted_link_opens_public_url_and_retains_cited_evidence(self):
        url = "https://example.org/terms?plan=monthly"
        quote = "订阅首月 9 元。"
        client = client_with(
            turn(),
            cited_excerpt(quote, url),
            extracted(finding("first_price", "900", quote, "W1")),
        )
        result = submit(client, url + "&tracking=sample#billing").answer
        messages = [call.kwargs for call in client.create.call_args_list]
        self.assertNotIn("tools", messages[0])
        self.assertEqual(json.loads(messages[1]["input"])["网页链接"], [url])
        self.assertNotIn("tracking", messages[1]["input"])
        self.assertNotIn("tools", messages[2])
        self.assertEqual(result["facts"][0]["status"], "review")
        self.assertEqual(result["facts"][0]["values"][0]["sources"][0]["url"], url)
        self.assertTrue(all(item["status"] == "unknown" for item in result["task"]["items"]))

    def test_search_sends_only_public_query_scope(self):
        client = client_with(
            turn(search_requested=True, service="示例音乐", channel="App Store", focus="cancel"),
            {"output": [{"type": "web_search_call", "status": "completed"}]},
        )
        result = submit(client, "帮我查示例音乐在 App Store 的取消方式，我的备注是只在此对话使用。").answer
        self.assertEqual(json.loads(client.create.call_args.kwargs["input"]), {
            "服务公开名称": "示例音乐", "购买渠道": "App Store", "优先查找": "取消步骤、截止时间和扣费后果",
        })
        self.assertEqual(result["search"]["status"], "no_sources")

    def test_clear_do_not_browse_instruction_prevents_tool_use(self):
        client = client_with(turn(search_requested=True, service="示例音乐"))
        result = submit(client, "不要联网。参考 https://example.org/terms，示例音乐首月多少？").answer
        client.create.assert_called_once()
        self.assertNotIn("search", result)

    def test_independent_search_receives_only_public_query_and_respects_offline(self):
        web = Mock(return_value={"status": "no_sources", "results": [], "pages": []})
        client = client_with(turn(search_requested=True, service="示例音乐", channel="App Store", focus="cancel"))
        message = "帮我查示例音乐在 App Store 怎么取消。我的账号备注：private-account-note。"
        submit(client, message, web_search=web)
        self.assertEqual(web.call_args.args, ("示例音乐", "App Store"))
        self.assertNotIn("private-account-note", repr(web.call_args))
        client.create.assert_called_once()
        web.reset_mock()
        submit(client_with(turn(search_requested=True, service="示例音乐")),
               "不要联网，参考 https://example.org/terms。示例音乐首月多少？", web_search=web)
        web.assert_not_called()

    def test_page_text_is_evidence_but_search_snippets_are_not(self):
        from web_evidence import web_materials
        result = {"status": "complete", "pages": [], "results": [{"text": "搜索摘要首月9元", "citations": []}]}
        self.assertEqual(web_materials(result, 1), [])
        result["pages"] = [{"url": "https://example.org/terms", "title": "真实页面", "text": "首月 12 元。"},
                           {"url": "http://localhost/private", "title": "本机", "text": "不可引用"}]
        materials = web_materials(result, 2)
        self.assertEqual(len(materials), 1)
        self.assertEqual(materials[0].content, "首月 12 元。")
        self.assertEqual(materials[0].turn, 2)

    def test_public_steps_are_cited_but_cannot_verify_the_users_account(self):
        quote = "在 iPhone 上，打开设置，选择订阅，点击取消订阅。"
        web = Mock(return_value={"status": "complete", "results": [], "pages": [{
            "url": "https://example.org/help", "title": "官方帮助", "text": quote + "\n示例：自动续费已关闭。"}]})
        client = client_with(turn(search_requested=True, service="示例视频", focus="cancel", stage="exit"),
                             extracted(observations=[finding("action", quote, quote, "W1"),
                                                     finding("renewal_state", "closed", "自动续费已关闭。", "W1")]))
        answer = submit(client, "帮我查示例视频怎么取消", web_search=web).answer
        items = {item["field"]: item for item in answer["task"]["items"]}
        self.assertEqual(items["action"]["status"], "review")
        self.assertEqual(items["action"]["values"][0]["sources"][0]["quote"], quote)
        self.assertEqual(items["renewal_state"]["status"], "unknown")

    def test_deeper_page_is_sent_to_model_and_can_supply_a_cited_finding(self):
        pages = [{"url": f"https://example.org/terms/{number}", "title": f"示例视频协议 {number}",
                  "text": "示例视频次月起每月 25 元。" if number == 5 else "示例视频公开说明。"}
                 for number in range(1, 6)]
        web = Mock(return_value={"status": "complete", "results": [], "pages": pages})
        client = client_with(turn(search_requested=True, service="示例视频"),
                             extracted(finding("renewal_price", "2500", "次月起每月 25 元", "W5")))
        analyzed = submit(client, "帮我查示例视频的续费价格", web_search=web)
        content = str(client.create.call_args.kwargs["input"])
        self.assertIn("材料 W5", content)
        self.assertIn("https://example.org/terms/5", content)
        entry = next(item for item in analyzed.context["findings"] if item[0] == "renewal_price")
        self.assertEqual(entry[2]["url"], "https://example.org/terms/5")

    def test_link_that_is_not_public_is_not_sent_to_web_tool(self):
        client = client_with(turn())
        result = submit(client, "https://localhost/terms").answer
        client.create.assert_called_once()
        self.assertEqual(result["search"]["status"], "no_sources")

    def test_follow_up_recalculates_using_prior_evidence_without_resending_file(self):
        entries = [{**entry, "source_id": "F1"} for entry in COMPLETE_TERMS]
        client = client_with(turn(*entries), turn(same_subscription=True, months=3, duration_quote="按三个月算", focus="cost"))
        initial = submit(client, attachments=[upload("条款截图.png", PNG)])
        analyzed = submit(client, "按三个月算", previous=initial.context)
        result = analyzed.answer
        follow_up = client.create.call_args.kwargs
        self.assertFalse(any(part["type"] == "input_image" for part in follow_up["input"][0]["content"]))
        self.assertTrue(result["duration_explicit"])
        self.assertEqual(result["months"], 3)
        self.assertEqual(result["turn"], 2)
        self.assertEqual(analyzed.pending_estimate["amount"], "51.00 元")

    def test_separate_subscription_does_not_reuse_prior_price(self):
        client = client_with(turn(*COMPLETE_TERMS, service="示例音乐"), turn(service="另一个应用", same_subscription=True))
        initial = submit(client, "示例音乐\n" + OFFER + TERMS)
        result = submit(client, "换个订阅。我想看另一个应用。", previous=initial.context).answer
        self.assertEqual(result["service"], "另一个应用")
        self.assertIsNone(result["estimate"])
        self.assertEqual(result["facts"], [])

    def test_search_without_target_requests_only_the_name_or_link(self):
        client = client_with(turn(search_requested=True, service="跟商家说"))
        result = submit(client, "可以帮我联网查一下吗？").answer
        client.create.assert_called_once()
        self.assertEqual(result["search"]["status"], "needs_query")

    def test_duration_cannot_be_inferred_without_a_quote_from_the_message(self):
        client = client_with(turn(*COMPLETE_TERMS, months=3, duration_quote="想用三个月"))
        result = submit(client, OFFER + TERMS).answer
        self.assertFalse(result["duration_explicit"])
        self.assertEqual(result["estimate"]["amount"], "1.00 元")

    def test_cancellation_question_does_not_ask_for_unrelated_pricing_details(self):
        client = client_with(turn(COMPLETE_TERMS[3], *COMPLETE_TERMS[5:], focus="cancel"))
        result = submit(client, "连续包月。" + TERMS + "\n我只想知道取消条件。").answer
        cutoff = next(item for item in result["facts"] if item["field"] == "cutoff")
        self.assertEqual(cutoff["status"], "found")
        self.assertIsNone(result["estimate"])
        self.assertTrue(all("价格" not in question for question in result["questions"]))

    def test_web_failure_preserves_the_material_check(self):
        client = client_with(turn(*COMPLETE_TERMS), ModelError("网页工具暂时不可用。"))
        result = submit(client, OFFER + TERMS + "\nhttps://example.org/terms").answer
        self.assertEqual(result["estimate"]["amount"], "1.00 元")
        self.assertEqual(result["search"]["status"], "error")

    def test_result_from_other_channel_does_not_replace_original_task(self):
        client = client_with(
            turn(observations=[finding("renewal_state", "active", "自动续费已开启")], channel="官网"),
            turn(observations=[finding("renewal_state", "closed", "自动续费已关闭")],
                 channel="App Store", same_subscription=False),
        )
        first = submit(client, "官网自动续费已开启")
        result = submit(client, "App Store自动续费已关闭", previous=first.context, update_kind="result")
        self.assertNotEqual(first.context["task_id"], result.context["task_id"])
        self.assertEqual(result.context["scope"]["channel"], "App Store")
        self.assertIn("scope_notice", result.answer)
        self.assertEqual(first.context["observations"][0][1], "active")

    def test_explicit_scope_conflict_requires_correction_before_updating(self):
        for kind in ("result", "correction"):
            with self.subTest(kind=kind):
                client = client_with(turn(channel="App Store", same_subscription=False,
                                          observations=[finding("renewal_state", "closed", "自动续费已关闭")]))
                with self.assertRaisesRegex(ValueError, "范围不同"):
                    submit(client, "App Store自动续费已关闭", scope={"channel": "官网"}, update_kind=kind)

    def test_model_is_required_at_the_chat_entry(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}), self.assertRaises(ModelError) as raised:
            analyze_chat({"message": OFFER, "consent": True})
        self.assertEqual(raised.exception.status, 503)


if __name__ == "__main__":
    unittest.main()
