"""Offline web authorization checks. Even the HTTP adapter uses in-memory sockets."""
from contextlib import ExitStack
import json
import socket
import unittest
from unittest.mock import Mock, patch

from agent.budget import Budget
from agent.permissions import Access, Denied
from analysis_jobs import AnalysisJobs, Cancelled, Control
import web_tools


URL = "https://support.example.org/"
SCOPE = {"web": True, "service": "Example", "region": "香港", "topics": ["取消"],
         "domains": ["support.example.org"]}


class LocalPages:
    controlled = True

    def __init__(self):
        self.queries = []
        self.pages = []

    def search_public_web(self, *, approved_query, deadline, before_request):
        self.queries.append(approved_query)
        return [URL + "help"]

    def read_public_page(self, url, *, deadline, before_request):
        before_request(url)
        self.pages.append(url)
        return {"url": url, "title": "示例", "text": "条款", "links": []}


def response(status=200, body=b"", **headers):
    result = Mock(status=status)
    result.isclosed.return_value = False
    result.getheaders.return_value = list({"content-type": "text/plain", **headers}.items())
    result.read1.side_effect = [body, b""]
    return result


def search_protocol():
    data = {"id": 2, "result": {"content": [{"type": "text", "text": "URL: " + URL + "terms"}]}}
    return [response(body=b'{"id":1,"result":{}}'), response(204),
            response(body=json.dumps(data).encode())]


class PermissionTests(unittest.TestCase):
    def setUp(self):
        # Do not let a failing assertion accidentally enable a network fallback.
        patches = ExitStack()
        self.addCleanup(patches.close)
        self.dns = patches.enter_context(patch("web_tools.socket.getaddrinfo", side_effect=AssertionError))
        addr = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.215.14", 443))
        self.resolve = patches.enter_context(patch("web_tools._resolve", return_value=[addr]))
        self.sock = patches.enter_context(patch("web_tools.socket.socket")).return_value
        patches.enter_context(patch("web_tools.ssl.create_default_context"))
        self.http = patches.enter_context(patch("web_tools.http.client.HTTPConnection")).return_value
        self.pages = LocalPages()
        self.events = []

    def access(self, approve=None, *, http=False, scope=SCOPE, guard=lambda: None, budget=None):
        access = Access(scope, guard, approve, budget or Budget(), web_tools if http else self.pages)
        access.emit = lambda event, **fields: self.events.append((event, fields))
        return access

    def denied(self, code, call, *args, **kwargs):
        with self.assertRaises(Denied) as error:
            call(*args, **kwargs)
        self.assertEqual(error.exception.code, code)

    def test_s04_preflight_is_pure_and_approval_applies_to_one_query(self):
        approve = Mock(return_value=True)
        access = self.access(approve)
        self.assertEqual(self.access().extra_topics(), [])
        self.assertIn("退款", access.extra_topics())
        self.assertNotIn("取消", access.extra_topics())
        request = dict(fields=["topic1", "region"], extra_topic="退款")
        access.preflight("request_search", request)
        self.denied("field_not_allowed", access.preflight, "search_web", request)
        self.assertEqual(access.counts, {"search": 0, "read": 0, "http": 0})
        self.assertEqual((self.events, self.pages.queries), ([], []))
        approve.assert_not_called()
        access.search(**request)
        self.assertEqual(approve.call_args.args[0]["value"], "Example 香港 取消 退款")
        self.assertEqual(self.pages.queries, ["Example 香港 取消 退款"])
        self.assertNotIn("退款", access.terms.values())
        access.search(["region"])
        approve.assert_called_once()
        self.assertEqual(self.pages.queries[-1], "Example 香港")
        self.assertEqual([data["approved_query"] for stage, data in self.events if stage == "transport"],
                         self.pages.queries)
        self.assertNotIn("Example", str([data for stage, data in self.events if stage == "consent"]))

    def test_s04_refusal_and_timeout_do_not_retry_in_english_or_disable_existing_scope(self):
        for decision, code in ((False, "approval_refused"), (None, "approval_timeout"),
                               (TimeoutError(), "approval_timeout")):
            with self.subTest(decision=decision):
                approve = Mock(side_effect=[decision])
                access = self.access(approve)
                self.denied(code, access.search, ["region", "topic1"], extra_topic="退款")
                self.assertEqual(self.events[-1][1]["code"], code)
                self.assertNotIn("退款", access.extra_topics())
                self.denied(code, access.search, ["topic1", "region"], "en", "退款")
                approve.assert_called_once()
                self.assertEqual(access.counts["search"], 0)
                access.search(["topic1"])
                self.assertEqual(self.pages.queries[-1], "Example 取消")

    def test_s04_stop_or_lost_budget_after_approval_makes_no_request(self):
        def stop():
            if approve.called:
                raise Cancelled()

        approve = Mock(return_value=True)
        access = self.access(approve, guard=stop)
        with self.assertRaises(Cancelled):
            access.search(["region"], extra_topic="退款")
        self.assertEqual(self.events[-1][1]["code"], "cancelled")
        clock = [0]
        def wait(_):
            clock[0] = 126
            return True
        access = self.access(wait, budget=Budget(clock=lambda: clock[0]))
        self.denied("budget_exhausted", access.search, ["region"], extra_topic="退款")
        self.assertFalse(self.pages.queries)

    def test_s04_job_expiry_is_distinct_from_refusal_and_stop(self):
        jobs = AnalysisJobs()
        request = {"kind": "query", "value": "SYNTHETIC", "reason": "test"}
        job = dict(status="running", started_at=jobs.clock(), events=[], cancel_requested=False)
        control = Control(jobs, job)
        self.assertIsNone(control.approve(request, 0))
        self.assertIsNone(control.approve(request, 0.001))
        self.assertNotIn("SYNTHETIC", str(job))
        self.assertEqual(job["status"], "running")
        job["cancel_requested"] = True
        with self.assertRaises(Cancelled):
            control.approve(request, 0)

    def test_s05_read_requires_a_returned_link_and_rejects_repeats(self):
        access = self.access()
        for target in (URL + "help", "L1", "L99"):
            self.denied("unknown_link", access.read, target)
        link = access.search(["service"])["candidates"][0]["link"]
        self.assertEqual(access.read(link)["text"], "条款")
        self.denied("repeated_link", access.read, link)
        self.assertEqual(access.counts, {"search": 1, "read": 1, "http": 0})
        self.assertEqual(self.pages.pages, [URL + "help"])
        self.resolve.assert_not_called()

    def test_s05_missing_text_timeout_and_failed_dns_are_distinct(self):
        access = self.access(http=True)
        access._links([URL + name for name in ("short", "timeout", "dns")])
        self.http.getresponse.side_effect = [response(body=b"empty"), TimeoutError()]
        for link, code in (("L1", "empty_document"), ("L2", "transport_failed"),
                           ("L3", "transport_failed")):
            if link == "L3":
                self.resolve.side_effect = web_tools.WebToolError("synthetic")
            with self.assertRaises(web_tools.WebToolError) as error:
                access.read(link)
            self.assertEqual(error.exception.code, code)
        self.assertEqual((access.counts["http"], access.http_sent, access.http_received), (3, 2, 1))

    def test_s05_never_exposes_unreturned_links_or_transport_errors(self):
        access = self.access()
        access._links([URL])
        links = [{"url": URL + str(n)} for n in range(26)]
        self.pages.read_public_page = Mock(side_effect=[
            {"url": URL, "links": links, "text": ""}, TimeoutError("SYNTHETIC_PRIVATE")])
        result = access.read("L1")
        self.assertEqual(len(result["links"]), 25)
        self.denied("unknown_link", access.read, "L27")
        with self.assertRaises(web_tools.WebToolError) as error:
            access.read("L2")
        self.assertEqual(error.exception.code, "transport_failed")
        self.assertNotIn("SYNTHETIC_PRIVATE", str(error.exception))
        self.assertEqual(self.events[-1], ("transport", {"target": URL + "0"}))

    def test_s06_allow_by_host_but_not_sibling_or_parent(self):
        approve = Mock(side_effect=[True, False])
        access = self.access(approve)
        a = "https://News.Example.org.:443/a?session=synthetic"
        b = "https://news.example.org/b"
        access._links([a, b, "https://example.org/a"])
        access.read("L1")
        access.read("L2")
        self.denied("recipient_denied", access.read, "L3")
        self.assertEqual(approve.call_count, 2)
        self.assertEqual(approve.call_args_list[0].args[0]["value"], "https://news.example.org/a")
        self.assertEqual(self.pages.pages, ["https://news.example.org/a", b])
        self.assertEqual(access.counts, {"search": 0, "read": 2, "http": 0})

    def test_s06_refusal_blocks_different_path_and_redirect_without_second_prompt(self):
        approve = Mock(return_value=False)
        access = self.access(approve, http=True)
        access._links(["https://NEWS.example.org./a", "https://news.example.org/b", URL + "start"])
        self.http.getresponse.return_value = response(302, location="https://news.example.org/c")
        for link in ("L1", "L2", "L3"):
            self.denied("recipient_denied", access.read, link)
        approve.assert_called_once()
        self.assertEqual(self.http.request.call_args.args[1], "/start")
        self.http.request.assert_called_once()
        self.assertEqual(access.counts, {"search": 0, "read": 1, "http": 1})
        self.assertEqual((access.http_sent, access.http_received), (1, 1))
        self.assertNotIn("example.org", str(self.events))

    def test_s07_canonical_order_aliases_and_limits(self):
        access = self.access()
        first = access.preflight("search_web", {"fields": ["topic1", "region", "topic1"]})
        second = access.preflight("search_web", {"fields": ["service", "region", "topic1"]})
        self.assertEqual(first, second)
        access.search(["topic1", "region", "topic1"])
        self.denied("repeated_query", access.search, ["region", "topic1"])
        access.search(["region", "topic1"], "en")
        self.assertEqual(self.pages.queries, ["Example 香港 取消", "Example Hong Kong cancel"])
        self.denied("budget_exhausted", access.search, ["service"])
        access._links([URL + str(i) for i in range(5)])
        for i in range(4):
            access.read("L" + str(i + 1))
        self.denied("budget_exhausted", access.read, "L5")
        self.assertEqual(access.counts, {"search": 2, "read": 4, "http": 0})
        access = self.access()
        access.search(["service"])
        self.denied("repeated_query", access.search, ["service"], "en")

    def test_s07_assembled_query_checks_180_chars(self):
        for count in (33, 34):
            access = self.access(scope=dict(web=True, service="a"*48, region="b"*48,
                                            plan="c"*48, channel="d"*count))
            if count == 33:
                access.search(["region", "plan", "channel"])
                self.assertEqual(len(self.pages.queries[-1]), 180)
            else:
                self.denied("invalid_length", access.search, ["region", "plan", "channel"])
                self.assertEqual(access.counts["search"], 0)

    def test_s08_three_remaining_http_calls_are_necessary_and_sufficient(self):
        approve = Mock(return_value=True)
        access = self.access(approve, http=True)
        access.counts["http"] = 10
        self.denied("budget_exhausted", access.preflight, "request_search",
                    {"fields": ["service"], "extra_topic": "退款"})
        self.denied("budget_exhausted", access.search, ["service"], extra_topic="退款")
        approve.assert_not_called()
        self.resolve.assert_not_called()
        self.assertEqual(access.counts["search"], 0)
        access.counts["http"] = 9
        self.http.getresponse.side_effect = search_protocol()
        self.assertEqual(access.search(["service"])["candidates"][0]["url"], URL + "terms")
        self.assertEqual((access.counts["http"], access.http_sent, access.http_received), (12, 3, 3))
        self.assertEqual([e for e, _ in self.events], ["send", "receive"] * 3)
        self.assertEqual(self.http.request.call_count, 3)

    def test_s08_final_http_slot_used_only_for_authorized_first_hop(self):
        approve = Mock(return_value=True)
        access = self.access(approve, http=True)
        access.counts["http"] = 11
        access._links([URL])
        self.http.getresponse.return_value = response(302, location="https://other.example.org/")
        self.denied("budget_exhausted", access.read, "L1")
        self.assertEqual((access.counts["http"], access.http_sent, access.http_received), (12, 1, 1))
        approve.assert_not_called()

    def test_s08_cancel_before_send_and_between_search_steps(self):
        for stage in ("dns", "inflight"):
            stopped = []
            self.resolve.reset_mock()
            self.http.request.reset_mock()
            def guard():
                if stopped:
                    raise Cancelled()
            access = self.access(http=True, guard=guard)
            def resolve(*args):
                if stage == "dns":
                    stopped.append(True)
                return self.resolve.return_value
            self.resolve.side_effect = resolve
            def receive():
                stopped.append(True)
                return search_protocol()[0]
            self.http.getresponse.side_effect = receive
            with self.assertRaises(Cancelled):
                access.search(["region"])
            expected = int(stage == "inflight")
            self.assertEqual((access.counts["http"], access.http_sent, access.http_received),
                             (1, expected, expected))
            self.assertEqual(self.http.request.call_count, expected)
            self.resolve.assert_called_once()
