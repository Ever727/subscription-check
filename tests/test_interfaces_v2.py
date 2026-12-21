"""Contract tests against the actual tool catalog, dispatch and review path."""
import json
import re
import unittest

from agent.budget import Budget
from agent.demo import case_input, FixtureWeb, reply, URL
from agent.evidence import Ledger
from agent.permissions import Denied
from agent.tools import Tools, SKILLS, QUESTIONS
from tests.test_runtime_v2 import Model, claim, draft, run, verdict


PICTURE = {"kind": "image", "label": "已处理页", "content": "data:image/png;base64,AA==", "page": 8}
TEXT = {"kind": "text", "label": "公开条款", "content": "原" * 5000 + "末", "truncated": True}
SCOPE = case_input()["scope"]


def catalog(scope=None, *, materials=(), approval=None):
    ledger = Ledger("材料见附件", materials, [], "normal")
    return Tools(ledger, scope or {}, lambda: None, approval, Budget(), FixtureWeb("A"), lambda *a: None)


def call(name, **args):
    return reply(tool=name, args=args)


def group(*requests):
    result = call("list_evidence")
    calls = result["choices"][0]["message"]["tool_calls"] = []
    for i, request in enumerate(requests):
        op = request["choices"][0]["message"]["tool_calls"][0]
        calls.append({**op, "id": str(i)})
    return result


def rendered(model):
    return [json.loads(msg["content"]) for msg in model.calls[-1][0] if msg["role"] == "tool"]


class InterfaceChecks(unittest.TestCase):
    def test_C03_calculation_can_recover_from_an_invented_document_id(self):
        terms = "月费25元，开通费25元。未引用内容"
        fee = {"id":"E2-monthly", "quote":"月费25元", "value":"25", "unit":"money"}
        setup = {**fee, "id":"E2", "quote":"开通费25元"}
        args = {"expression":"p+a", "currency":"CNY", "inputs":{"p":fee, "a":setup}}
        fixed = {**args, "inputs":{"p":{**fee,"id":"E2"}, "a":setup}}
        model = Model(call("calculate", **args), call("calculate", **fixed),
                      draft(claim("首月合计{amount}。", "月费25元", "E2", calculation="K1")),
                      verdict("SUPPORTED"))
        result = run(model, "首月多少钱？", materials=[{"kind":"text","label":"合成套餐","content":terms}])
        feedback = json.loads(model.calls[1][0][-1]["content"])
        self.assertEqual(feedback["allowed"], ["E1","E2"])
        self.assertEqual(feedback["code"], "stale_reference")
        self.assertNotIn("E2-monthly", str(feedback))
        self.assertNotIn("未引用内容", str(feedback))
        self.assertEqual(result["answer"], "首月合计50元。")
        self.assertEqual(result["usage"]["calls"], 4)

    def test_D01_S01_S02_S03_examples_use_only_the_public_fields(self):
        for scope, base in (({}, 7), ({"web": True}, 7), ({"web": False, "service": "X"}, 7),
                            ({"web": True, "service": "Spotify"}, 9), (SCOPE, 9),
                            ({"web": True, "plan": "Premium"}, 9)):
            for interactive in (False, True):
                for pictures in ([], [PICTURE]):
                    t = catalog(scope, approval=(lambda _: True) if interactive else None, materials=pictures)
                    specs = {row["function"]["name"]: row["function"] for row in t.definitions()}
                    self.assertEqual(len(specs), base + len(pictures) + (interactive and base == 9))
                    self.assertEqual("request_search" in specs, interactive and base == 9)
                    if base == 7:
                        self.assertFalse(set(specs) & {"read_webpage", "search_web"})
                        continue
                    desc = specs["search_web"]["description"]
                    fields = json.loads(re.search(r"fields=(\[.*?\])", desc)[1])
                    name, args = t.parse({"name": "search_web", "arguments": json.dumps({"fields": fields})})
                    self.assertTrue(t.preflight(name, args))
                    with self.assertRaises(Denied):
                        t.parse({"name": "search_web", "arguments": '{"fields":[],"extra_topic":"退款"}'})
                    self.assertEqual(t.access.counts["search"], 0)

    def test_S09_specific_error_never_echoes_invalid_field_value(self):
        secret = "INVALID_OPTION_TEST_VALUE"
        model = Model(call("search_web", fields=[secret]), call("ask_user", field="page"))
        result = run(model, scope=SCOPE, transport=FixtureWeb("A"))
        response = rendered(model)[0]
        self.assertEqual((response["path"], response["code"]), ("fields[0]", "field_not_allowed"))
        self.assertIn("region", response["allowed"])
        self.assertNotIn(secret, str(result) + str(response))
        self.assertFalse(any(result["usage"]["web"].values()))

    def test_E01_skills(self):
        tools = catalog()
        for skill in SKILLS[1:5]:
            self.assertIn("skill", tools.execute("consult_skill", {"name": skill}))
        for skill in ("other", "../file", "evidence_review"):
            with self.assertRaises(Denied):
                tools.parse({"name": "consult_skill", "arguments": json.dumps({"name": skill})})

    def test_S09_no_attempt_no_approval_empty_and_transport_are_distinct(self):
        def search(**options):
            return run(Model(call("search_web", fields=["region"]), call("ask_user", field="page")),
                       scope=SCOPE, **options)
        web = FixtureWeb("A")
        never = run(Model(call("ask_user", field="page")), scope=SCOPE, transport=web)
        self.assertNotIn("search_web", never["telemetry"]["tools"])
        denied = run(Model(call("request_search", fields=["region"], extra_topic="退款"),
                           call("ask_user", field="page")), scope=SCOPE, transport=web)
        self.assertIn("denied_approval_unavailable", denied["diagnostics"])
        web.search_public_web = lambda **kwargs: []
        empty = search(transport=web)
        self.assertIn("no_candidates", empty["diagnostics"])
        def unavailable(**kwargs):
            raise TimeoutError("private_timeout_text")
        web.search_public_web = unavailable
        failed = search(transport=web)
        self.assertIn("web_unavailable", failed["diagnostics"])
        self.assertNotIn("private_timeout_text", str(failed))
        self.assertEqual([r["usage"]["web"]["search"] for r in (never, denied, empty, failed)], [0, 0, 1, 1])
        self.assertFalse(any(r["claims"] for r in (never, denied, empty, failed)))

    def test_E02_directory_refresh_only_when_ledger_changes(self):
        tools = catalog(SCOPE)
        first = tools.execute("list_evidence", {})
        self.assertEqual(first, tools.execute("list_evidence", {}))
        tools.execute("search_web", {"fields": ["region"]})
        page = tools.execute("read_webpage", {"link": "L1"})
        second = tools.execute("list_evidence", {})
        self.assertEqual((len(first), len(second)), (1, 2))
        self.assertEqual(page["document"]["id"], second[-1]["id"])
        tools.ledger.web(FixtureWeb("A").pages[URL])
        self.assertEqual(tools.execute("list_evidence", {}), second)
        self.assertEqual(tools.actions.count("list_evidence"), 2)

    def test_E03_E04_pagination_types_and_image_anchor(self):
        tools = catalog(materials=[TEXT, PICTURE])
        head = tools.execute("read_document", {"id": "E2"})
        tail = tools.execute("read_evidence", {"id": "E2", "offset": 5000})
        self.assertTrue(head["more"] and tail["truncated"])
        self.assertFalse(tail["more"])
        self.assertEqual(head["text"] + tail["text"], TEXT["content"])
        image = tools.execute("inspect_image", {"id": "E3", "region": "右上角"})
        self.assertEqual(image["page"], 8)
        self.assertNotIn("text", image)
        for name, args in (("inspect_image", {"id": "E1", "region": "底部"}),
                           ("inspect_image", {"id": "E3", "region": ""}),
                           ("read_document", {"id": "E1"}), ("read_evidence", {"id": "E3", "offset": 0}),
                           *(("read_evidence", {"id": "E2", "offset": n}) for n in (-1, 5002, True))):
            with self.assertRaises(Denied):
                tools.preflight(*tools.parse({"name": name, "arguments": json.dumps(args)}))

    def test_R01_allowed_questions_and_no_gap_escape(self):
        for field, text in QUESTIONS.items():
            self.assertEqual(run(Model(call("ask_user", field=field)))["answer"], text)
        for bad in (call("ask_user", field="保证可以退款？"), call("submit_answer", claims=[], gaps=["保证可以退款？"])):
            result = run(Model(bad, call("ask_user", field="scope")))
            self.assertNotIn("保证", str(result))
        result = run(Model(draft(gaps=["保证可以退款？"])))
        self.assertNotIn("保证", str(result))
        checked = reply({"verdicts":[{"id":"G1", "verdict":"SUPPORTED"}], "missing":[], "retry":False})
        result = run(Model(draft(gaps=["请确认购买渠道。"]), checked))
        self.assertEqual(result["gaps"], [QUESTIONS["provider"]])

    def test_R02_same_direct_and_tool_review_contract(self):
        for direct in (True, False):
            for refs, valid in ((1, True), (10, True), (0, False), (11, False)):
                candidate = {"text": "已关闭", "refs": [{"id": "E1", "quote": "已关闭"}] * refs}
                msg = draft(candidate) if direct else call("submit_answer", claims=[candidate], gaps=[])
                model = Model(msg, verdict("SUPPORTED") if valid else msg)
                self.assertEqual(bool(run(model)["claims"]), valid)

    def test_R03_invalid_sibling_prevents_search_in_both_orders(self):
        for other in (call("ask_user", field="date"), call("submit_answer", claims=[], gaps=["terms"]),
                      call("read_webpage", link="L1"), call("search_web", fields=["bad"]),
                      call("read_document", id="E1"), call("calculate", expression="p", currency="USD", inputs={})):
            for inverse in (True, False):
                requests = [call("search_web", fields=["region"]), other]
                model = Model(group(*(requests[::-1] if inverse else requests)), call("ask_user", field="scope"))
                result = run(model, scope=SCOPE, transport=FixtureWeb("A"))
                self.assertEqual(result["actions"], [])
                self.assertFalse(any(result["usage"]["web"].values()))
                self.assertFalse(result["state"]["sources"])
                self.assertEqual(len(rendered(model)), 2)
                self.assertIn("batch_skipped", [r["code"] for r in rendered(model)])

    def test_R04_valid_and_invalid_groups(self):
        ten = group(*(call("read_evidence", id="E1", offset=n) for n in range(10)))
        good = Model(ten, call("ask_user", field="scope"))
        run(good, "前后各十个字的长消息足够进行分段")
        replies = [r["tool_call_id"] for r in good.calls[1][0] if r["role"] == "tool"]
        self.assertEqual(replies, [str(i) for i in range(10)])
        for count, key in ((11, "2"), (2, ""), (2, "0"), (2, None)):
            request = group(*(call("search_web", fields=["region"]) for _ in range(count)))
            request["choices"][0]["message"]["tool_calls"][1]["id"] = key
            result = run(Model(request), scope=SCOPE, transport=FixtureWeb("A"))
            self.assertEqual(result["actions"], [])
            self.assertIn("invalid_group", result["diagnostics"])
        tools = catalog()
        tools.parse({"name": "list_evidence", "arguments": "{}".ljust(32000)})
        for args in ("{}".ljust(32001), "{", '{"a":1,"a":2}'):
            with self.assertRaises(Denied):
                tools.parse({"name": "list_evidence", "arguments": args})

    def test_R05_prior_approval_can_be_withdrawn_even_without_a_new_source(self):
        model = Model(draft(claim("保留歌单", "保留歌单")), verdict("SUPPORTED", missing=["其他"]),
                      draft(claim("已取消", "已取消")), verdict("SUPPORTED", "INSUFFICIENT"))
        result = run(model, "已取消并保留歌单")
        self.assertEqual([c["text"] for c in result["claims"]], ["已取消"])
        self.assertFalse(result["review_complete"])
        items = json.loads(model.calls[-1][0][-1]["content"])["candidates"]
        self.assertEqual({c["claim_ref"] for c in items}, {"r1.C1", "r2.C1"})

    def test_R06_exact_time_and_usage_stop(self):
        now = [0]
        budget = Budget(clock=lambda: now[0])
        for seconds, action, stage in ((125, budget.can_investigate, "agent"),
                                      (155, budget.can_finish, "draft")):
            now[0] = seconds - .1
            self.assertTrue(action([]), stage)
            now[0] = seconds
            self.assertFalse(action([]), stage)
        request = call("search_web", fields=["region"])
        request["usage"] = {"total_tokens": 120000}
        result = run(Model(request), scope=SCOPE, transport=FixtureWeb("A"))
        self.assertEqual(result["actions"], [])
        self.assertEqual(result["usage"]["calls"], 1)

    def test_R07_location_only_does_not_reset_stale_count(self):
        model = Model(call("inspect_image", id="E2", region="上半页"),
                      call("inspect_image", id="E2", region="下半页"),
                      draft(claim("已关闭", "已关闭")), verdict("SUPPORTED"))
        result = run(model, materials=[PICTURE])
        self.assertEqual(result["usage"]["stages"][-2]["stage"], "draft")
