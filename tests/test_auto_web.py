"""Public query planning, scoped transport and reviewed answers. No external traffic."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent.auto_web import prepare_scope
from agent.budget import Budget
from agent.permissions import Access, Denied
from providers.deepseek import DeepSeek, create_connection
from storage.local import _scope
from storage.v3 import V3Service
from tests.test_v3_runtime import Wire, YES, packet, tool
from tests.test_v3_service import ident, send
from web_tools import SEARCH_URL, fetch_public_url, page_content, MAX_PAGE_CHARS, WebToolError


REQUEST = "帮我查一下 B 站大会员的取消和退款条件"
PAGE = "https://help.example.org/vip"
TERMS = "https://help.example.org/terms"
OTHER = "https://other.example.org/refund"


def plan(text, scope=None, **opts):
    return prepare_scope({"auto_web": True}, _scope(scope or {}), text, **opts)


class Planning(unittest.TestCase):
    def test_explicit_targets_only_and_public_fields(self):
        scope = plan(REQUEST + "。我的订单编号是123456，备注是私密信息。")
        self.assertTrue(scope["auto"])
        self.assertEqual(scope["service"], "B 站大会员")
        self.assertCountEqual(scope["topics"], ["取消", "退款"])
        self.assertNotIn("私密", str(scope))
        self.assertNotIn("123456", str(scope))
        for message, service, channel, region in (
            ("帮我查示例音乐在 App Store 怎么取消。我的账号备注是保密的。", "示例音乐", "App Store", ""),
            ("请帮我联网查询 ChatGPT Plus 的订阅价格", "ChatGPT Plus", "", ""),
            ("please search for Spotify subscription pricing", "Spotify", "", ""),
            ("look up the refund policy for Example Music", "Example Music", "", ""),
            ("请联网查怎么取消 B站大会员", "B站大会员", "", ""),
            ("帮我查美国区 Netflix 的取消条件", "Netflix", "", "美国"),
        ):
            with self.subTest(message=message):
                proposal = plan(message)
                self.assertEqual((proposal["service"], proposal["channel"], proposal["region"]),
                                 (service, channel, region))

    def test_search_requests_isolate_service_from_billing_questions(self):
        for message, service, topics in (
            ("请联网帮我查一下 B 站大会员可以退款吗？", "B 站大会员", ["退款"]),
            ("B站大会员怎么取消自动续费？请帮我查一下。", "B站大会员", ["取消", "自动续费"]),
            ("帮我查一下 ChatGPT Plus 的付款周期、订阅价格和取消政策", "ChatGPT Plus", ["计费", "价格", "取消"]),
            ("帮我查 ChatGPT Plus 每个月多少钱？", "ChatGPT Plus", ["价格"]),
            ("能不能联网查一下开通“ChatGPT Plus”需要多少钱？", "ChatGPT Plus", ["价格"]),
            ("现在 ChatGPT Plus 多少钱，帮我查一下。", "ChatGPT Plus", ["价格"]),
            ("我想知道 ChatGPT Plus 月费，请帮我查一下。", "ChatGPT Plus", ["价格"]),
            ("ChatGPT Plus官网订阅每月价格是多少？请联网搜索。", "ChatGPT Plus", ["价格"]),
            ("Can you search the web for Example Music monthly pricing?", "Example Music", ["价格"]),
            ("Please look up the price of Example Music.", "Example Music", ["价格"]),
            ("How much does Example Music cost? Please check online.", "Example Music", ["价格"]),
            ("How much is Example Music per month? Please look it up.", "Example Music", ["价格"]),
        ):
            with self.subTest(message=message):
                proposal = plan(message)
                self.assertTrue(proposal["web"])
                self.assertEqual(proposal["service"], service)
                self.assertCountEqual(proposal["topics"], topics)

    def test_region_and_channel_are_separate_from_model_or_plan_name(self):
        for message, channel in (
            ("查一下 ChatGPT Plus 美国官网每个月多少钱？", "官网"),
            ("Can you look up the monthly price of ChatGPT Plus in the US?", ""),
            ("Search online for the annual price of ChatGPT Plus in the United States.", ""),
            ("Please look up the US price of ChatGPT Plus on the official website.", "官网"),
        ):
            with self.subTest(message=message):
                proposal = plan(message)
                self.assertTrue(proposal["web"])
                self.assertEqual((proposal["service"], proposal["region"], proposal["channel"]),
                                 ("ChatGPT Plus", "美国", channel))
                self.assertEqual(proposal["topics"], ["价格"])

    def test_trailing_instruction_requires_a_single_public_question_and_no_opt_out(self):
        for message in (
            "ChatGPT Plus 多少钱？", "请帮我算一下总价，帮我查一下。",
            "示例：B站大会员怎么退款？请联网搜索。",
            "订单123456怎么退款？请联网搜索。",
            "我朋友小林想了解 B 站大会员的价格，帮我查一下。",
            "ChatGPT Plus 多少钱？请联网搜索。\n不要联网。",
            "ChatGPT Plus 多少钱？\n请联网搜索。",
            "What is the price of my plan? Please search online.",
            "What does Music cost? Please check online.\nDo not look up anything.",
        ):
            with self.subTest(message=message):
                self.assertFalse(plan(message)["web"])

    def test_url_first_and_short_question_only_narrows_public_topics(self):
        for question, topics in (
            ("请看这个页面，说明 Plus 每月多少钱，API 费用是否包含在内，能不能一次买一年？", ["价格"]),
            ("每月多少钱", ["价格"]),
            ("How much does Example Plus cost on the US App Store?", ["价格"]),
            ("请问该会员如何取消，是否可以退款？", ["退款", "取消"]),
        ):
            with self.subTest(question=question):
                proposal = plan(PAGE + "\n" + question)
                self.assertEqual(proposal["service"], "help.example.org")
                self.assertEqual((proposal["region"], proposal["channel"]), ("", ""))
                self.assertCountEqual(proposal["topics"], topics)
                self.assertEqual(proposal["seed_links"], [PAGE])
        for other in ("这是一个网页？", "条款价格为 10 元", "第一段\n请问如何退款？", "我的订单123456价格是多少？",
                      "材料" * 100 + "如何退款？", "查一下这个链接 " + OTHER):
            with self.subTest(other=other):
                self.assertEqual(plan(PAGE + "\n" + other)["topics"], plan(PAGE)["topics"])
        self.assertFalse(plan(PAGE + "\n只看已有材料，不联网查价格。")["web"])

    def test_opt_out_always_wins_and_manual_domains_do_not_expand(self):
        manual = {"web": True, "service": "示例服务", "domains": ["help.example.org"]}
        for text in ("不要联网", "请勿联网", "不用去网上查", "不需要上网", "不要再去搜索", "仅根据提供的材料", "只看附件",
                     "全部依据我贴的内容", "不要浏览", "不能联网", "不可以联网", "don't browse", "do not search",
                     "please don't look it up", "no searching"):
            for scope in (None, manual):
                with self.subTest(text=text):
                    self.assertFalse(plan(REQUEST + "，" + text + "\n" + PAGE, scope)["web"])
        self.assertFalse(plan(REQUEST, demo=True)["web"])
        self.assertFalse(plan(REQUEST, allow_web=False)["web"])
        self.assertFalse(prepare_scope({"auto_web": False}, _scope({}), PAGE)["web"])
        self.assertFalse(prepare_scope({}, _scope({"auto": True, "seed_links": [PAGE]}), PAGE)["web"])
        limited = plan(PAGE + "\n" + OTHER, manual)
        self.assertNotIn("auto", limited)
        self.assertEqual(limited["seed_links"], [PAGE])
        self.assertEqual(limited["domains"], manual["domains"])

    def test_private_or_unrelated_content_is_not_a_search_request(self):
        for text in ("本月花了10元，帮我算一下", "帮我查看附件里的订阅条款", "查账单里的费用", "下面是示例：帮我查 B站大会员的取消条件",
                     "帮我查订单123456的退款条件", "帮我查账号private-account-note的退款条件",
                     "帮我查这个会员的退款条件", "可以帮我联网查一下吗？", "帮我查 alice@example.org 的订阅政策",
                     "https://localhost/private", "http://127.0.0.1", "https://help.example.org/profile/123",
                     "https://alice:pass@example.org/", "https://help.example.org/orders/1"):
            with self.subTest(text=text):
                self.assertFalse(plan(text)["web"])

    def test_large_help_page_keeps_a_separate_limit_for_visible_text(self):
        body = b"<script>" + b"x" * 1_666_827 + b"</script><main>" + b"help " * 3000 + b"</main>"
        with patch("web_tools._request", return_value=(200, {"content-type": "text/html"}, body)):
            fetched = fetch_public_url(PAGE)
            page = page_content(*fetched)
        self.assertEqual(len(page["text"]), MAX_PAGE_CHARS)
        self.assertIn("help", page["text"])
        self.assertNotIn("xx", page["text"])
        with patch("web_tools._request", return_value=(200, {}, b"x" * 2_000_001)):
            with self.assertRaises(WebToolError):
                fetch_public_url(PAGE)

    def test_redacted_urls_and_no_reuse_of_private_or_stale_fields(self):
        full = PAGE + "?plan=pro&tracking=secret#etc"
        scope = plan("查一下这个链接 " + full + "\n" + full)
        self.assertEqual(scope["seed_links"], [PAGE + "?plan=pro"])
        self.assertEqual(scope["domains"], ["help.example.org"])
        self.assertEqual(scope["service"], "help.example.org")
        stale = {"service": "Spotify", "plan": "不外发", "region": "美国", "channel": "App Store"}
        self.assertEqual(plan(REQUEST, stale), plan(REQUEST))
        matched = plan("帮我查 spotify 的价格", stale)
        self.assertEqual(matched["service"], "Spotify")
        self.assertEqual(matched["region"], "美国")
        self.assertEqual(matched["plan"], "")


class PublicWeb:
    """Each exchange goes through the real preflight and HTTP budget."""
    def __init__(self):
        self.queries, self.pages = [], []
        self.urls = [PAGE]
        self.links = [{"url": TERMS, "label": "会员条款"}]

    def search_public_web(self, *, approved_query, deadline, before_request):
        self.queries.append(approved_query)
        for _ in range(3):
            before_request(SEARCH_URL)
        return self.urls

    def read_public_page(self, url, *, deadline, before_request):
        before_request(url)
        self.pages.append(url)
        return {"title": "服务", "url": url, "text": "可以取消。" if url == PAGE else "会员期内可取消。",
                "links": self.links if url == PAGE else []}


class AutomaticResearch(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.web = PublicWeb()
        self.wire = Wire(["可以取消。〔W1_1〕", YES])
        client = DeepSeek(create_connection("fixture"), transport=self.wire)
        self.service = V3Service(Path(root.name), key="fixture",
                                 client_factory=lambda *_: client, transport=self.web)
        self.session = self.service.new()

    def preview(self, message=REQUEST, **changes):
        return self.service.preview({**ident(self.session), "demo": False, "message": message,
                                     "auto_web": True, **changes})

    def test_no_request_until_send_and_same_evidence_for_isolated_review(self):
        draft = self.preview(REQUEST + "，我的订单号是987654321")
        self.assertEqual(self.web.queries + self.web.pages + self.wire.calls, [])
        self.session = send(self.service, draft)
        self.assertEqual(self.web.queries, ["B 站大会员 退款 取消"])
        self.assertEqual(self.web.pages, [PAGE])
        first, review = map(packet, self.wire.calls)
        self.assertEqual(first["documents"], review["documents"])
        self.assertNotIn("initial_web", review)
        self.assertEqual(first["initial_web"]["read"][0]["source"], "W1_1")
        result = self.session["turns"][-1]["result"]
        self.assertEqual(result["citations"][0]["kind"], "web")
        self.assertEqual(result["usage"]["web"], {"search": 1, "read": 1, "http": 4})
        same = self.preview("再帮我查 B站大会员 的价格", scope={"service": "B 站大会员"}, history_selection=[1])
        self.assertEqual(same["history_selection"], [1])
        other = self.preview("帮我查 Spotify 的订阅价格", history_selection=[1])
        self.assertEqual((other["mode"], other["history_selection"]), ("switch", []))
        self.assertEqual([d["id"] for d in other["documents"]], ["U2"])

    def test_english_search_uses_approved_aliases_and_keeps_original_service(self):
        self.wire.replies[0] = "Cancellation is possible.〔W1_1〕"
        turn = send(self.service, self.preview("Can you look up the monthly price of Example Plus in the US?"))
        self.assertEqual(self.web.queries, ["Example Plus United States price"])
        self.assertEqual(packet(self.wire.calls[0])["answer_language"], "en")
        self.assertEqual(turn["turns"][0]["result"]["review"]["decision"], "approve")

    def test_pasted_seed_discloses_only_clean_path_and_can_follow_buried_terms(self):
        self.web.links[:0] = [{"url": f"{PAGE}/{n}", "label": "其他"} for n in range(35)]
        self.wire.replies.insert(0, tool("read_webpage", link="L2"))
        self.wire.usage.append(500)
        self.wire.replies[1] = "会员期内可取消。〔W1_2〕"
        draft = self.preview(PAGE + "?token=secret#tracking")
        self.assertEqual(draft["scope"]["seed_links"], [PAGE])
        result = send(self.service, draft)["turns"][0]["result"]
        self.assertEqual(self.web.queries, [])
        self.assertEqual(self.web.pages, [PAGE, TERMS])
        entry = packet(self.wire.calls[0])["initial_web"]["read"][0]["links"][0]
        self.assertEqual(entry, {"link": "L2", "url": TERMS, "label": "会员条款"})
        self.assertEqual(result["citations"][0]["label"], "W1_2")

    def test_model_can_refine_but_cannot_exceed_shared_search_budget(self):
        self.wire.replies[:0] = [tool("search_web", fields=["topic1"]), tool("search_web", fields=[])]
        self.wire.usage.extend([500, 500])
        result = send(self.service, self.preview())["turns"][0]["result"]
        self.assertEqual(self.web.queries, ["B 站大会员 退款 取消", "B 站大会员 退款"])
        self.assertEqual(result["usage"]["web"], {"search": 2, "read": 1, "http": 7})
        self.assertEqual(result["tool_errors"][0]["code"], "budget_exhausted")

    def test_region_filter_and_extra_domain_refusal_are_sticky(self):
        self.web.urls = ["https://example.org/us/refund", PAGE]
        self.web.links = [{"url": OTHER, "label": "详情"}]
        prompts = []
        access = Access(plan("帮我查香港示例服务的退款条件"), lambda: None, prompts.append,
                        Budget(), self.web)
        candidates = access.search(["topic1"])["candidates"]
        self.assertEqual([c["url"] for c in candidates], [PAGE])
        link = access.read("L1")["links"][0]["link"]
        with self.assertRaises(Denied):
            access.read(link)
        self.web.urls = [OTHER]
        access.search(["topic1"], language="en")
        with self.assertRaises(Denied):
            access.read(link)
        self.assertEqual(len(prompts), 1)
        self.assertEqual(self.web.pages, [PAGE])

    def test_offline_follow_up_can_cite_prior_webpage_without_more_traffic(self):
        self.session = send(self.service, self.preview())
        self.wire.replies.extend(["可以取消。〔W1_1〕", YES])
        self.wire.usage.extend([500, 500])
        old_scope = self.session["turns"][-1]["scope"]
        draft = self.preview("请勿联网。仅根据上次材料，怎样取消？", history_selection=[1],
                             scope={k: old_scope[k] for k in ("service", "region", "channel", "plan")})
        self.assertFalse(draft["scope"]["web"])
        self.assertEqual([d["id"] for d in draft["documents"] if d["kind"] == "web"], ["W1_1"])
        answer = send(self.service, draft)["turns"][-1]["result"]
        self.assertEqual(answer["citations"][0]["label"], "W1_1")
        self.assertEqual(answer["usage"]["web"], {"search": 0, "read": 0, "http": 0})
        self.assertEqual(len(self.web.queries), 1)
        self.assertEqual(self.web.pages, [PAGE])
        self.assertFalse({"read_webpage", "search_web", "request_search"} &
                         {t["function"]["name"] for t in self.wire.calls[2]["tools"]})

    def test_narrow_preview_removes_all_network_tools(self):
        self.assertTrue(self.preview()["scope"]["web"])
        draft = self.preview(auto_web=False)
        self.wire.replies[0] = "未提供可供核实的条款。"
        send(self.service, draft)
        self.assertEqual(self.web.queries + self.web.pages, [])
        self.assertNotIn("search_web", [t["function"]["name"] for t in self.wire.calls[0]["tools"]])
