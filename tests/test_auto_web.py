"""Offline tests of model-directed research and explicit, single-use approvals."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from agent.auto_web import prepare_scope
from agent.budget import Budget
from agent.permissions import Access, Denied
from providers.deepseek import DeepSeek, create_connection
from storage.local import _scope
from storage.v3 import V3Service
from tests.test_v3_runtime import Wire, YES, packet, tool, response
from tests.test_v3_service import ident
from web_tools import SEARCH_URL, fetch_public_url, page_content, WebToolError


REQUEST = "帮我查一下 B 站大会员的取消和退款条件"
NATURAL = "帮我看看网易云音乐有有哪些会员，订阅一个月和一年都要多少钱，哪个更划算"
PAGE = "https://help.example.org/vip"
TERMS = "https://help.example.org/terms"
OTHER = "https://other.example.org/refund"


def plan(text, scope=None, **opts):
    return prepare_scope({"auto_web": True}, _scope(scope or {}), text, **opts)


def send_approved(service, preview, *, decide=lambda request: True):
    job = service.start({**ident(preview), "preview_id": preview["preview_id"], "consent": True})["job_id"]
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        data = service.jobs.read(job)
        if data["status"] == "approval":
            request = data["approval"]
            service.jobs.decide(job, request["id"], decide(request))
        elif data["status"] == "complete":
            return data["result"]
        elif data["status"] != "running":
            raise AssertionError(data.get("message"))
        time.sleep(.003)
    raise AssertionError("job timeout")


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


class PreviewBoundaries(unittest.TestCase):
    def test_no_intent_is_guessed_from_question_language_or_keywords(self):
        # The preview records a capability choice. No externally granted fields.
        questions = (NATURAL, REQUEST, "Hi", "ChatGPT Plus 多少钱？", "只按账单算一算",
                     "What is the annual cost?", "帮我查看附件里的订阅条款",
                     "请联网查美国区 Example 在 App Store 的付款周期和取消条件。")
        for text in questions:
            with self.subTest(text=text):
                self.assertEqual(plan(text), {**_scope({}), "auto": True, "seed_links": []})

    def test_user_switches_and_restricted_modes_cannot_be_overridden(self):
        inputs = {"auto_web": True, "auto": True, "seed_links": [PAGE]}
        forged = _scope(inputs)
        for kwargs in ({"demo": True}, {"allow_web": False}):
            self.assertEqual(prepare_scope(inputs, forged, REQUEST + PAGE, **kwargs), _scope({}))
        for data in ({"auto_web": False}, {}, {"auto_web": 1}):
            self.assertEqual(prepare_scope(data, forged, REQUEST + PAGE), _scope({}))

    def test_manual_domains_cannot_expand_from_message(self):
        manual = {"service": "Example", "web": True, "topics": ["价格"], "domains": ["help.example.org"]}
        limited = plan(PAGE + "\n" + OTHER + " 搜所有服务", manual)
        self.assertNotIn("auto", limited)
        self.assertEqual(limited["seed_links"], [PAGE])
        self.assertEqual(limited["domains"], manual["domains"])
        self.assertEqual(limited["topics"], ["价格"])

    def test_private_links_and_forged_permissions_are_not_exposed(self):
        for text in ("https://localhost/private", "http://127.0.0.1",
                     "https://help.example.org/profile/123", "https://alice:pass@example.org/",
                     "https://help.example.org/orders/1", "https://www.example.org/checkout",
                     "https://www.example.org/help?product=sk-testsecret"):
            with self.subTest(text=text):
                self.assertEqual(plan(text)["seed_links"], [])
        with patch("socket.getaddrinfo", side_effect=AssertionError):
            full = PAGE + "?plan=pro&tracking=secret#etc"
            scope = plan("查一下这个链接 " + full + "\n" + full,
                         {"auto": True, "topics": ["不应外发"], "seed_links": [OTHER]})
            self.assertEqual(scope["seed_links"], [PAGE + "?plan=pro"])
            self.assertEqual(scope["domains"] + scope["topics"], [])
            self.assertEqual(scope["service"], "")

    def test_large_help_page_keeps_visible_text_and_enforces_download_limit(self):
        body = b"<script>" + b"x" * 1_666_827 + b"</script><main>" + b"help " * 3000 + b"</main>"
        with patch("web_tools._request", return_value=(200, {"content-type": "text/html"}, body)):
            fetched = fetch_public_url(PAGE)
            page = page_content(*fetched)
        self.assertEqual(page["text"], ("help " * 3000).strip())
        self.assertFalse(page["truncated"])
        self.assertIn("help", page["text"])
        self.assertNotIn("xx", page["text"])
        with patch("web_tools._request", return_value=(200, {}, b"x" * 2_000_001)):
            with self.assertRaises(WebToolError):
                fetch_public_url(PAGE)



class ModelResearch(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.web = PublicWeb()
        self.wire = Wire([])
        client = DeepSeek(create_connection("fixture"), transport=self.wire)
        self.service = V3Service(Path(root.name), key="fixture",
                                 client_factory=lambda *_: client, transport=self.web)
        self.session = self.service.new()
        self.prompts = []

    def script(self, *steps):
        self.wire.replies.extend(steps)
        self.wire.usage.extend([500] * len(steps))

    def preview(self, message=REQUEST, **changes):
        return self.service.preview({**ident(self.session), "demo": False, "message": message,
                                     "auto_web": True, **changes})

    def run_job(self, draft, allow=True):
        def decide(item):
            self.prompts.append(item)
            return allow(item) if callable(allow) else allow
        self.session = send_approved(self.service, draft, decide=decide)
        return self.session["turns"][-1]["result"]

    def tools(self, index=0):
        return {v["function"]["name"] for v in self.wire.calls[index]["tools"]}

    def test_search_argument_uses_only_the_query_section_from_the_loaded_skill(self):
        self.script("已有报价足够。", YES)
        self.run_job(self.preview("我在比较两档家庭套餐。"))
        fn = next(t["function"] for t in self.wire.calls[0]["tools"]
                  if t["function"]["name"] == "propose_search")
        props = fn["parameters"]["properties"]
        from agent.v3.skills import load_skills
        method = load_skills()["web_research"]
        hint = props["keywords"]["description"]
        self.assertTrue(hint)
        self.assertIn(hint, method)
        self.assertNotIn("##", hint)
        self.assertNotIn("description", props["service"])
        self.assertFalse(self.web.pages or self.web.queries)

    def test_natural_question_exact_approval_model_selects_pages_and_review_has_sources(self):
        self.web.urls = [{"url":PAGE, "label":"促销导航"}, {"url":OTHER, "label":"现行资费"}]
        self.script(tool("propose_search", service="网易云音乐", keywords="会员种类 月卡 年卡"),
                    tool("read_webpage", link="L2"), "可以取消。〔W1_1〕", YES)
        p = self.preview(NATURAL + "。我的订单号是987654321。")
        self.assertEqual(self.web.queries + self.web.pages + self.wire.calls, [])
        self.assertEqual(p["search_recipient"], SEARCH_URL)
        result = self.run_job(p)
        self.assertIn("propose_search", self.tools())
        self.assertNotIn("search_web", self.tools())
        self.assertNotIn("initial_web", packet(self.wire.calls[0]))
        self.assertEqual([p["kind"] for p in self.prompts], ["research"])
        self.assertEqual([p["value"] for p in self.prompts], self.web.queries)
        self.assertEqual(self.web.queries, ["网易云音乐 会员种类 月卡 年卡"])
        self.assertEqual(self.web.pages, [OTHER])
        observation = json.loads(self.wire.calls[1]["messages"][-1]["content"])
        self.assertEqual(observation["web_remaining"], {"search": 1, "read": 4, "http": 9,
                                                       "max_tool_rounds": 3, "rounds_with_revision": 1})
        choices = observation["result"]["candidates"]
        self.assertEqual(choices[1]["label"], "现行资费")
        review = packet(self.wire.calls[-1])
        self.assertNotIn("促销导航", str(review))
        self.assertEqual(review["web_activity"]["pages_with_text"], 1)
        self.assertEqual(review["documents"][-1]["url"], OTHER)
        self.assertNotIn("tool_calls", str(self.wire.calls[-1]["messages"]))
        self.assertNotIn("会员种类 月卡 年卡", str(review))
        self.assertEqual(result["citations"][0]["kind"], "web")
        self.assertEqual(result["usage"]["web"], {"search": 1, "read": 1, "http": 4})

    def test_middle_exception_can_be_located_read_and_cited_without_refetch(self):
        exception = "第二期内须另办提前解约，未办理仍需付第三期。"
        body = "甲" * 19800 + exception + "乙" * 19800 + "最后一行"
        self.web.read_public_page = self._long_html(body)
        self.script(tool("read_webpage", link="L1"),
                    tool("search_memory", kind="web", query="提前解约"),
                    tool("read_evidence", source="W1_1.12"),
                    "第二期内要另办提前解约，否则还会收第三期。〔W1_1.12〕", YES)
        result = self.run_job(self.preview("关续费就够吗？" + PAGE))
        self.assertNotIn(exception, str(self.wire.calls[1]))
        self.assertIn("W1_1.12", str(self.wire.calls[2]))
        self.assertIn(exception, str(packet(self.wire.calls[-1])))
        self.assertNotIn("最后一行", str(packet(self.wire.calls[-1])))
        self.assertEqual(self.web.pages, [PAGE])
        self.assertEqual(result["incomplete_sources"], {"partial": ["W1_1"]})
        self.assertEqual(result["citations"][0]["start"], 19800)
        self.assertEqual(self.session["turns"][-1]["sources"][-1]["content"], body)

    def _long_html(self, text):
        def fetch(url, *, deadline, before_request):
            self.web.pages.append(url)
            before_request(url)
            return page_content(url, "text/html", f"<main>{text}</main>".encode())
        return fetch

    def test_model_chosen_terms_search_the_whole_page_but_are_not_sent_to_the_site(self):
        term = "提前解除"
        text = "甲" * 16198 + term + "补十二元。" + "乙" * 15400
        self.web.read_public_page = self._long_html(text)
        self.script(tool("read_webpage", link="L1", find=["试用", "退款", "支付", "扣款", term]),
                    "解约需要补十二元。〔W1_1.10〕", YES)
        result = self.run_job(self.preview("要补多少钱？" + PAGE))
        found = json.loads(self.wire.calls[1]["messages"][-1]["content"])["result"]
        self.assertEqual([item["id"] for item in found["fragments"]], ["W1_1.8", "W1_1.9", "W1_1.10"])
        self.assertEqual(found["unread_ranges"], [[1, 7], [11, 18]])
        self.assertEqual(self.web.pages, [PAGE])
        self.assertEqual(self.web.queries, [])
        self.assertEqual(result["citations"][0]["label"], "W1_1.10")
        self.assertEqual(result["usage"]["web"]["read"], 1)

    def test_partially_seen_web_requires_read_fragment_citations(self):
        from agent.v3.sources import Catalog
        from tests.test_v3_runtime import preview
        catalog = Catalog(preview())
        catalog.register({"url": PAGE, "original_url": PAGE, "text": "甲" * 27000})
        refs, bad = catalog.citations("〔W1_1〕〔W1_1.14〕〔W1_1.2〕")
        self.assertEqual(bad, ["W1_1", "W1_1.14"])
        self.assertEqual([r["label"] for r in refs], ["W1_1.2"])
        catalog.read("W1_1.14")
        self.assertEqual(catalog.citations("〔W1_1.14〕")[1], [])

    def test_batch_reads_leave_room_for_correction_and_recheck(self):
        self.web.urls = [PAGE, OTHER]
        self.script(tool("propose_search", service="示例服务", keywords="取消 退款"),
                    tool("read_webpages", links=["L1", "L2"]),
                    "取消后能退款。〔W1_1〕", '{"decision":"revise","issues":[{"problem":"未证实退款"}]}',
                    "可以取消，尚无法核实退款。〔W1_1〕〔W1_2〕", YES)
        result = self.run_job(self.preview("示例服务取消后能退款吗？"))
        state = json.loads(self.wire.calls[2]["messages"][-1]["content"])["web_remaining"]
        self.assertEqual((state["rounds_with_revision"], state["read"]), (0, 2))
        self.assertEqual((result["usage"]["calls"], result["review"]["revision"]), (6, 2))
        self.assertEqual(result["review"]["decision"], "approve")
        self.assertEqual(self.web.pages, [PAGE, OTHER])

    def test_batch_checks_each_permission_and_cannot_guess_future_links(self):
        self.script(tool("read_webpages", links=["L1", "L3"]),
                    tool("read_webpages", links=["L1", "L2"]), "没有读取页面。", YES)
        result = self.run_job(self.preview(PAGE + "\n" + OTHER), allow=False)
        self.assertEqual([r["value"] for r in self.prompts], [PAGE])
        self.assertEqual(self.web.pages, [])
        self.assertEqual(result["tool_errors"][0]["code"], "unknown_link")
        self.assertEqual(result["usage"]["web"]["http"], 0)

    def test_one_bad_page_preserves_the_other_evidence(self):
        self.web.urls = [PAGE, OTHER]
        read = self.web.read_public_page
        def fetch(url, **options):
            if url == OTHER:
                raise WebToolError("unavailable", "empty_document")
            return read(url, **options)
        self.web.read_public_page = fetch
        self.script(tool("propose_search", service="示例服务", keywords="取消 退款"),
                    tool("read_webpages", links=["L2", "L1"]), "可以取消。〔W1_1〕", YES)
        result = self.run_job(self.preview("示例服务能取消吗？"))
        pages = json.loads(self.wire.calls[2]["messages"][-1]["content"])["result"]
        self.assertEqual([p["ok"] for p in pages], [False, True])
        self.assertEqual(result["usage"]["web"]["read"], 2)
        self.assertEqual(result["citations"][0]["label"], "W1_1")

    def test_long_investigation_never_releases_a_failed_draft(self):
        self.script(tool("propose_search", service="示例服务", keywords="取消 退款"),
                    tool("read_webpage", link="L1"), tool("read_webpage", link="L2"),
                    "一定可以退款。〔W1_1〕", '{"decision":"revise","issues":[{"problem":"未证实退款"}]}')
        result = self.run_job(self.preview("示例服务取消后能退款吗？"), allow=lambda p: p["kind"] != "revision")
        self.assertEqual(result["outcome"], "unavailable")
        self.assertEqual(result["usage"]["calls"], 5)
        self.assertEqual([p["kind"] for p in self.prompts], ["research", "revision"])
        self.assertIn("追加 1 次", self.prompts[-1]["value"])
        self.assertIn("revision_declined", result["diagnostics"])
        self.assertNotIn("一定可以退款", result["answer"])

    def test_deep_investigation_requires_separate_approval_for_two_extra_calls(self):
        self.script(tool("propose_search", service="示例服务", keywords="取消"),
                    tool("read_webpage", link="L1"),
                    tool("propose_search", service="示例服务", keywords="退款"),
                    tool("read_webpage", link="L2"),
                    "一定可以退款。〔W1_1〕", '{"decision":"revise","issues":[{"problem":"未证实退款"}]}',
                    "可以取消，尚无法核实退款。〔W1_1〕", YES)
        p = self.preview("示例服务取消后能退款吗？")
        self.assertEqual((p["budget"]["calls"], p["budget"]["revision_extension"]), (6, 2))
        result = self.run_job(p)
        self.assertEqual([p["kind"] for p in self.prompts], ["research", "research", "revision"])
        self.assertIn("追加 2 次", self.prompts[-1]["value"])
        self.assertEqual(result["usage"]["calls"], 8)
        self.assertEqual(result["review"]["decision"], "approve")
        self.assertEqual([packet(b)["phase"] for b in self.wire.calls[6:]], ["repair", "recheck"])
        self.assertFalse(any(b.get("tools") for b in self.wire.calls[6:]))

    def test_no_forced_research_even_for_explicit_keywords_or_link(self):
        self.script("只根据材料，现有信息不足。", YES)
        p = self.preview("请勿联网。以下是示例：帮我查一下价格。\n" + PAGE)
        result = self.run_job(p)
        self.assertEqual(self.prompts + self.web.queries + self.web.pages, [])
        self.assertEqual(result["usage"]["calls"], 2)
        self.assertTrue(packet(self.wire.calls[0])["provided_links"])
        self.assertEqual(result["usage"]["web"]["http"], 0)

    def test_pasted_link_needs_domain_consent_then_model_can_follow_terms(self):
        self.web.links[:0] = [{"url": f"{PAGE}/{n}", "label": "其他"} for n in range(35)]
        self.script(tool("read_webpage", link="L1"), tool("read_webpage", link="L26"),
                    "会员期内可取消。〔W1_2〕", YES)
        p = self.preview(PAGE + "?token=secret#tracking")
        self.assertEqual(p["scope"]["seed_links"], [PAGE])
        result = self.run_job(p)
        self.assertEqual(self.web.queries, [])
        self.assertEqual([(r["kind"], r["value"]) for r in self.prompts], [("domain", PAGE)])
        self.assertEqual(self.web.pages, [PAGE, TERMS])
        self.assertEqual(packet(self.wire.calls[0])["provided_links"], [{"link": "L1", "url": PAGE}])
        data = json.loads(self.wire.calls[1]["messages"][-1]["content"])
        self.assertEqual(data["result"]["links"][-1], {"link": "L26", "url": TERMS, "label": "会员条款"})
        self.assertEqual(result["citations"][0]["label"], "W1_2")

    def test_no_search_or_third_party_if_approval_refused_even_in_parallel_batch(self):
        self.script(response(("propose_search", {"service":"Example", "keywords":"annual price"}),
                             ("propose_search", {"service":"Example", "keywords":"monthly price"}),
                             ("read_webpage", {"link":"L1"})), "没有可核实的依据。", YES)
        result = self.run_job(self.preview(NATURAL + " " + PAGE), allow=False)
        self.assertEqual(len(self.prompts), 1)
        self.assertFalse(self.web.queries or self.web.pages)
        self.assertEqual(result["usage"]["web"]["http"], 0)
        self.assertEqual(packet(self.wire.calls[-1])["web_activity"]["denied"], ["approval_refused"])

    def test_proposal_timeout_or_no_handler_never_grants_authority(self):
        for decide in (None, lambda _: None):
            access = Access(plan(NATURAL), lambda: None, decide, Budget(), self.web)
            for terms in ("会员 年费", "年付订阅"):
                with self.assertRaises(Denied):
                    access.propose_search("音乐", terms)
            self.assertEqual(access.counts["http"], 0)
            self.assertFalse(access.domains or access.terms or self.web.queries)

    def test_screen_credentials_before_any_prompt_and_reject_arbitrary_urls(self):
        self.script(response(
            ("propose_search", {"service":"Example", "keywords":"订单123456"}),
            ("propose_search", {"service":"Example", "keywords":"sk-" + "fake" * 5}),
            ("propose_search", {"service":"Example", "keywords":"138 0000 0000"}),
            ("propose_search", {"service":"Example", "keywords":"alice@example.org"}),
            ("propose_search", {"service":"Example", "keywords":"价格", "url":OTHER}),
            ("read_webpage", {"link":OTHER}),
            ("search_web", {"fields":["service"]})), "无法取得资料。", YES)
        result = self.run_job(self.preview())
        self.assertEqual(len(result["tool_errors"]), 7)
        self.assertFalse(self.prompts or self.web.queries or self.web.pages)

    def test_model_can_refine_but_cannot_exceed_shared_search_budget(self):
        self.script(response(*[("propose_search", {"service":"Example", "keywords":words})
                               for words in ("plans", "plans", "yearly price", "third")]),
                    "Insufficient evidence.", YES)
        result = self.run_job(self.preview("Is there an annual membership for Example?"))
        self.assertEqual(self.web.queries, ["Example plans", "Example yearly price"])
        self.assertEqual([p["value"] for p in self.prompts], self.web.queries)
        self.assertEqual(result["usage"]["web"], {"search": 2, "read": 0, "http": 6})
        self.assertEqual([e["code"] for e in result["tool_errors"]], ["repeated_query", "budget_exhausted"])
        self.assertEqual(packet(self.wire.calls[0])["answer_language"], "en")

    def test_no_tool_authority_when_materials_only(self):
        self.script(tool("propose_search", service="Example", keywords="subscription"),
                    "请提供对应条款。", YES)
        p = self.preview(REQUEST + " " + PAGE, auto_web=False)
        self.assertEqual(p["search_recipient"], "")
        result = self.run_job(p)
        self.assertEqual(result["tool_errors"][0]["code"], "tool_unavailable")
        self.assertFalse(self.prompts or self.web.queries or self.web.pages)
        self.assertFalse(self.tools() & {"propose_search", "read_webpage", "read_webpages",
                                         "search_web", "request_search"})

    def test_manual_domain_allowlist_does_not_enable_open_proposals(self):
        manual = {"web":True, "service":"Example", "topics":["退款"], "domains":["help.example.org"]}
        self.script(tool("propose_search", service="Other", keywords="信息"), tool("read_webpage", link="L1"),
                    "可以取消。〔W1_1〕", YES)
        self.run_job(self.preview(PAGE + "\n" + OTHER, scope=manual))
        self.assertEqual(self.web.pages, [PAGE])
        self.assertFalse(self.prompts or self.web.queries)
        self.assertIn("search_web", self.tools())
        self.assertNotIn("propose_search", self.tools())

    def test_region_applicability_is_decided_by_model_and_domain_refusal_is_sticky(self):
        self.web.urls = ["https://example.org/us/refund", PAGE]
        self.web.links = [{"url": OTHER, "label": "详情"}]
        prompts = []
        scope = {"web": True, "auto": True, "service": "示例服务", "region": "香港", "topics": ["退款"]}
        access = Access(scope, lambda: None, prompts.append, Budget(), self.web)
        candidates = access.search(["topic1"])["candidates"]
        self.assertEqual([c["url"] for c in candidates], self.web.urls)
        link = access.read("L2")["links"][0]["link"]
        with self.assertRaises(Denied):
            access.read(link)
        self.web.urls = [OTHER]
        access.search(["topic1"], language="en")
        with self.assertRaises(Denied):
            access.read(link)
        self.assertEqual(len(prompts), 1)
        self.assertEqual(self.web.pages, [PAGE])
