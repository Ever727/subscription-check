"""Regression tests for blocked search results, consent boundaries and provenance."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import web_tools as web
from agent.budget import Budget
from agent.permissions import Access
from providers.deepseek import DeepSeek, create_connection
from storage.v3 import V3Service
from tests.test_auto_web import PublicWeb, REQUEST, PAGE, TERMS, OTHER, send_approved
from tests.test_v3_runtime import Wire, YES, packet, tool
from tests.test_v3_service import ident


def approved_scope():
    """Test a granted capability independently of the proposal workflow."""
    return {"web": True, "auto": True, "service": "B 站大会员",
            "topics": ["退款", "取消"], "domains": []}


class BlockedWeb(PublicWeb):
    def __init__(self):
        super().__init__()
        self.copies = []
        self.redirect = None
        self.error = "http_412"

    def read_public_page(self, url, *, deadline, before_request):
        before_request(url)
        if self.redirect:
            before_request(self.redirect)
        self.pages.append(url)
        raise web.WebToolError("SYNTHETIC_INTERNAL", self.error)

    def read_search_copy(self, url, *, deadline, before_request):
        for _ in range(3):
            before_request(web.SEARCH_URL)
        self.copies.append(url)
        return dict(url=url, text="可以取消。", title="会员服务协议", retrieval="exa", links=[])


class CopyTests(unittest.TestCase):
    def test_accept_only_a_matching_document_and_count_all_requests(self):
        text = "# 会员服务协议\nURL: " + PAGE + "\nPublished: 2025-01-01\n\n" + "只提供公开条款。" * 12
        result = {"content":[{"type":"text","text":text}]}
        network = []
        with patch("web_tools._mcp_call", side_effect=[({}, "session"), ({}, "session"), (result, "session")]) as rpc:
            page = web.read_search_copy(PAGE, deadline=None, before_request=network.append)
        self.assertEqual(network, [web.SEARCH_URL] * 3)
        self.assertEqual(rpc.call_args.args[1], {"name":"web_fetch_exa", "arguments":{
            "urls":[PAGE], "maxCharacters":web.MAX_PAGE_CHARS}})
        self.assertEqual(page["retrieval"], "exa")
        self.assertEqual(page["text"], "只提供公开条款。" * 12)
        self.assertFalse(page["truncated"])
        for bad in (text.replace(PAGE, OTHER), text.replace("# ", "Title: "),
                    text.replace("\n\n", "\n\nHighlights: "), text + "\nURL: " + OTHER,
                    text.replace("会员服务协议", "Access Denied"), text[:20]):
            with self.subTest(case=bad[:25]), patch("web_tools._exa_tool", return_value={
                    "content":[{"type":"text", "text":bad}]}), self.assertRaises(web.WebToolError):
                web.read_search_copy(PAGE, deadline=None, before_request=None)

    def test_pasted_url_redirect_manual_mode_and_network_safety_have_no_copy_fallback(self):
        for case in ("seed", "link", "manual", "redirect", "private", "budget"):
            with self.subTest(case=case):
                transport = BlockedWeb()
                scope = approved_scope()
                if case == "seed":
                    scope.update(domains=["help.example.org"], seed_links=[PAGE])
                elif case == "manual":
                    scope.update(auto=False, domains=["help.example.org"])
                access = Access(scope, lambda:None, None, Budget(), transport)
                if case == "link":
                    access.domains.add("help.example.org")
                    access._links([PAGE])
                elif case != "seed":
                    access.search(["service"])
                if case == "redirect":
                    transport.redirect = TERMS
                if case == "private":
                    transport.error = "transport_failed"
                if case == "budget":
                    access.counts["http"] = 9
                with self.assertRaises(web.WebToolError):
                    access.read("L1")
                self.assertEqual(transport.copies, [])
                self.assertLessEqual(access.counts["http"], 12)

    def test_single_copy_per_turn_and_sufficient_budget(self):
        transport = BlockedWeb()
        transport.urls = [PAGE, TERMS]
        access = Access(approved_scope(), lambda:None, None, Budget(), transport)
        access.search(["service"])
        self.assertEqual(access.read("L1")["retrieval"], "exa")
        with self.assertRaises(web.WebToolError):
            access.read("L2")
        self.assertEqual(transport.copies, [PAGE])
        self.assertEqual(access.counts, {"search":1, "read":2, "http":8})

    def test_model_selects_help_over_campaign_and_provenance_survives_review_and_restart(self):
        transport = BlockedWeb()
        transport.urls = ["https://www.example.org/activity-expired", PAGE]
        wire = Wire([tool("propose_search", service="B 站大会员", keywords="退款 取消"),
                     tool("read_webpage", link="L2"), "可以取消。〔W1_1〕", YES])
        client = DeepSeek(create_connection("fixture"), transport=wire)
        with TemporaryDirectory() as folder:
            root = Path(folder)
            s = V3Service(root, key="fixture", client_factory=lambda *_:client, transport=transport)
            p = s.preview({**ident(s.new()), "demo":False, "message":REQUEST, "auto_web":True})
            self.assertEqual(transport.queries + transport.copies, [])
            first = send_approved(s, p)
            self.assertEqual(transport.pages, [PAGE])
            self.assertEqual(transport.copies, [PAGE])
            initial, selection, writer, review = wire.calls
            self.assertFalse(any(x["kind"] == "web" for x in packet(initial)["documents"]))
            candidates = json.loads(selection["messages"][-1]["content"])["result"]["candidates"]
            self.assertEqual([row["url"] for row in candidates], transport.urls)
            source = json.loads(writer["messages"][-1]["content"])["result"]
            reviewed, = [x for x in packet(review)["documents"] if x["kind"] == "web"]
            for page in (source, reviewed):
                self.assertEqual(page["retrieval"], "exa")
                self.assertEqual(page["url"], PAGE)
                self.assertEqual(page["text"], "可以取消。")
            restored = V3Service(root).read(first["id"])
            turn = restored["turns"][0]
            self.assertEqual(turn["result"]["citations"][0]["label"], "W1_1")
            self.assertEqual(turn["result"]["usage"]["web"], {"search":1, "read":1, "http":7})
            self.assertEqual(turn["sources"][-1]["retrieval"], "exa")
            self.assertNotIn("SYNTHETIC_INTERNAL", str(restored))

    def test_many_links_still_expose_footer_terms_and_exclude_account_actions(self):
        links = "".join(f'<a href="/news/{i}">栏目</a>' for i in range(72))
        html = f'<nav>{links}</nav><footer><a href="/vip/protocol">自动续费服务协议</a></footer>'
        page = web.page_content(PAGE, "text/html; charset=utf-8", html.encode())
        self.assertEqual(len(page["links"]), web.MAX_LINKS)
        self.assertEqual(page["links"][-1]["label"], "自动续费服务协议")
        with self.assertRaises(web.WebToolError):
            web.public_url("https://example.org/backend-anon/checkout_pricing_config/configs/US")
