"""Offline contract tests. The scripted wire never contacts a model or web service."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import unittest

from agent.v3 import memory
from agent.v3.runtime import run_turn, skill_version, preview_access
from agent.v3.skills import instructions, load_skills
from analysis_jobs import Cancelled
from providers.deepseek import DeepSeek, create_connection


def doc(key, content, kind="text", turn=1):
    return dict(id=key, label=key, turn=turn, version=1, content=content, kind=kind)


def preview(**fields):
    return dict(dict(message="计划使用两个月", mode="normal", scope={"web": False}, number=1,
                     documents=[doc("U1", "计划使用两个月", "user"), doc("E1", "月费10元，无其他费用。")],
                     memory={"facts": [], "open_questions": []}), **fields)


def response(*calls):
    return {"role": "assistant", "reasoning_content": "transient-only",
            "tool_calls": [{"id": f"event{i}", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
                           for i, (name, args) in enumerate(calls)]}


def tool(action, **kw):
    return response((action, kw))


YES = '{"decision":"approve"}'
WRONG = "第一个月100元〔E1〕"
CORRECT = "两个月合计20元。〔U1〕〔E1〕"
REVISE = '{"decision":"revise","issues":[{"problem":"请按实际价格复算"}]}'


def packet(body):
    content = body["messages"][1]["content"]
    return json.loads(content[0]["text"] if isinstance(content, list) else content)


class Wire:
    def __init__(self, replies, usage=None):
        self.replies = list(replies)
        self.calls = []
        self.usage = [500] * len(replies) if usage is None else usage

    def __call__(self, url, body, *, timeout):
        step = len(self.calls)
        self.calls.append(deepcopy(body))
        mock = self.replies[step]
        if isinstance(mock, Exception):
            raise mock
        message = {"role": "assistant", "content": mock} if isinstance(mock, str) else mock
        return {"choices": [{"message": message, "finish_reason": "tool_calls" if message.get("tool_calls") else "stop"}],
                "usage": {"total_tokens": self.usage[step]}}


class FakeWeb:
    controlled = True
    url = "https://help.example.org/premium"

    def __init__(self):
        self.queries, self.pages = [], []

    def search_public_web(self, *, approved_query, deadline, before_request):
        self.queries.append(approved_query)
        return [self.url]

    def read_public_page(self, url, *, deadline, before_request):
        before_request(url)
        self.pages.append(url)
        return {"title": "本地模拟材料", "url": url, "text": "普通会员到期结束。", "links": []}


class TurnTests(unittest.TestCase):
    def execute(self, *answers, draft=None, usage=None, guard=lambda: None, approve=lambda _: False):
        self.wire = Wire(answers, usage)
        self.web = FakeWeb()
        client = DeepSeek(create_connection("fixture"), transport=self.wire)
        return run_turn(draft=draft or preview(), client=client, transport=self.web, guard=guard,
                        approve=approve, progress=lambda *_: None)

    def test_standalone_v3_does_not_load_legacy_business_modules(self):
        subprocess.run([sys.executable, "-B", "-c",
                        "import sys, agent.v3.runtime; assert not {'agent.state','agent.evidence',"
                        "'agent.tools','agent.runtime_r2','agent.billing','calculator'}.intersection(sys.modules)"],
                       cwd=Path(__file__).resolve().parents[1], check=True)

    def test_two_calls_prose_and_isolated_review(self):
        result = self.execute(CORRECT, YES)
        self.assertEqual(result["answer"], CORRECT)
        self.assertEqual([v["label"] for v in result["citations"]], ["U1", "E1"])
        self.assertIsNone(result["outcome"])
        self.assertEqual((result["usage"]["calls"], result["usage"]["total_tokens"]), (2, 1000))
        agent, review = self.wire.calls
        tools = {t["function"]["name"] for t in agent["tools"]}
        self.assertFalse({"submit_answer", "calculate_plan", "search_web"} & tools)
        self.assertNotIn("tools", review)
        self.assertNotIn("response_format", agent)
        self.assertEqual(review["response_format"]["type"], "json_object")
        self.assertEqual(packet(review)["candidate"], CORRECT)
        self.assertEqual(packet(agent)["documents"], packet(review)["documents"])

    def test_no_semantic_program_grader(self):
        result = self.execute(WRONG, YES)
        self.assertEqual(result["answer"], WRONG)

    def test_shared_evidence_rules_and_single_review_decision(self):
        skills = load_skills()
        for phase in ("agent", "draft", "review", "repair", "recheck"):
            with self.subTest(phase=phase):
                prompt = instructions(skills, phase, web=False)
                self.assertIn(skills["evidence_analysis"], prompt)
                if phase in ("review", "recheck"):
                    self.assertIn(YES, prompt)
                    self.assertNotIn("outcome", prompt)
                    self.assertNotIn("insufficient_evidence", prompt)
                    self.assertNotIn("approve_excerpt", prompt)
                    self.assertIn(skills["response_review"], prompt)
                    self.assertNotIn("paragraphs", prompt)

    def test_single_approval_covers_qualified_answers_and_questions_with_legacy_compatibility(self):
        for answer, label in [("按当前提供的报价，每月10元。〔E1〕其余款项待核。", "partial"),
                              ("请确认要选哪一个方案？", "clarification"), (CORRECT, "answered")]:
            for legacy in (True, False):
                with self.subTest(label=label, legacy=legacy):
                    receipt = json.dumps(dict(decision="approve", outcome=label)) if legacy else YES
                    r = self.execute(answer, receipt)
                    self.assertEqual(r["answer"], answer)
                    self.assertEqual(r["outcome"], label if legacy else None)
                    self.assertEqual(r["usage"]["calls"], 2)

    def test_unreviewed_and_rejected_answers_never_shown(self):
        r = self.execute(WRONG, REVISE, CORRECT, REVISE)
        self.assertNotIn(WRONG, str(r))
        self.assertNotIn(CORRECT, str(r))
        self.assertTrue(r["answer"])
        self.assertEqual(r["outcome"], "unavailable")
        self.assertEqual([packet(x)["phase"] for x in self.wire.calls], ["agent","review","repair","recheck"])
        self.assertNotIn("issues", packet(self.wire.calls[-1]))

    def test_once_revise_including_model_questions(self):
        q = "请提供续费页。"
        r = self.execute(WRONG, REVISE.replace("revise", "insufficient_evidence"), q,
                         '{"decision":"approve","outcome":"clarification"}')
        self.assertEqual((r["answer"], r["review"]["revision"], r["citations"]), (q, 2, []))
        checked = packet(self.wire.calls[-1])
        self.assertEqual(checked.pop("previous_candidate"), WRONG)
        self.assertEqual(checked["candidate"], q)
        self.assertNotIn(WRONG, str(checked) + str(r))

    def test_recheck_has_evidence_and_previous_feedback_but_no_private_history(self):
        old = "前期48元〔E1〕\n总额183元〔E1〕\n请确认。"
        new = "前期48元〔E1〕\n若前三个月为优惠期，合计183元〔E1〕\n请确认。"
        issue = dict(problem="核对优惠期长度", suggestion="保留条件式合计或说明缺口")
        decision = json.dumps(dict(decision="revise", issues=[issue], memory={"text":"rejected-note"}))
        r = self.execute(tool("get_task"), old, decision, new, YES)
        first, repair, again = map(packet, self.wire.calls[-3:])
        self.assertNotIn("previous_candidate", first)
        self.assertEqual(again["previous_candidate"], old)
        self.assertEqual(again["previous_issues"], repair["issues"])
        self.assertEqual(again["previous_issues"], [issue])
        self.assertEqual(again["candidate"], new)
        self.assertEqual(again["change"], {"first_line":2, "old_lines":1, "new_lines":1})
        self.assertEqual(again["documents"], first["documents"])
        self.assertEqual(len(self.wire.calls[-1]["messages"]), 2)
        self.assertNotIn("tools", self.wire.calls[-1])
        for marker in ("transient-only", "rejected-note"):
            self.assertNotIn(marker, str(r) + str(self.wire.calls[-3:]))
        self.assertNotIn(old, str(r["answer"]))
        self.assertNotIn("previous_issues", str(r))

    def test_legacy_excerpt_is_never_a_new_release_permission(self):
        part = "只有一个月时为10元。〔E1〕"
        text = part + "\n\n两个月应付20元。〔E1〕〔U1〕"
        selected = json.dumps(dict(decision="approve_excerpt", excerpt=part))
        for chain in [(text, selected), (WRONG, REVISE, text, selected)]:
            r = self.execute(*chain)
            self.assertEqual(r["diagnostics"], ["review_invalid"])
            self.assertEqual(r["outcome"], "unavailable")
            self.assertEqual(r["citations"], [])
            self.assertNotIn(part, str(r))
            self.assertNotIn("memory", r)
            self.assertEqual(len(self.wire.calls), len(chain))

    def test_no_implicit_partial_publication(self):
        block = "核对结果〔E1〕"
        for text, part in [
                ("前提：" + block + "\n\n待补证", block),
                (block + "仅在特定条件下。\n\n待补证", block),
                (block + "\n\n" + block, block),
                (block + "\n\n待补证", WRONG),
                ("假设〔E99〕\n\n待补证", "假设〔E99〕"),
                (block + "\n\n待补证", "待补证"),
                (block, block),
                (block + "\n\n待补证", "")]:
            with self.subTest(part=part, text=text):
                select = json.dumps(dict(decision="approve_excerpt", excerpt=part))
                r = self.execute(WRONG, REVISE, text, select)
                self.assertEqual(r["outcome"], "unavailable")
                self.assertEqual(r["diagnostics"][-1], "review_invalid")
                self.assertFalse(r["citations"])
        for extra in ({"issues":["有误"]}, {"memory":{}}, {"outcome":"answered"}):
            select = json.dumps(dict(decision="approve_excerpt", excerpt=block, **extra))
            r = self.execute(WRONG, REVISE, block + "\n\n待补证", select)
            self.assertIn("review_invalid", r["diagnostics"])

    def test_conflicting_full_and_excerpt_approvals_fail_closed(self):
        text = CORRECT + "\n\n待核验内容。"
        for extra in ({"scope":"excerpt"}, {"outcome":"excerpt"}, {"excerpt":CORRECT}, {"scope":"excerpt","excerpt":CORRECT}):
            mixed = json.dumps(dict(decision="approve", **extra))
            for sequence in ((text, mixed), (WRONG, REVISE, text, mixed)):
                r = self.execute(*sequence)
                self.assertEqual(r["diagnostics"], ["review_invalid"])
                self.assertNotIn("待核验内容", r["answer"])

    def test_malformed_marks_cannot_hide_next_to_valid_citations(self):
        for broken in ("〔E99〔E1〕〕", "〔E99", "E99〕", "〔E\n99〕"):
            part = CORRECT + broken
            receipt = json.dumps(dict(decision="approve_excerpt", excerpt=part))
            r = self.execute(WRONG, REVISE, part+"\n\n其余", receipt)
            self.assertIn("review_invalid", r["diagnostics"])
            self.assertEqual(r["outcome"], "unavailable")
            r = self.execute(part, YES, CORRECT, YES)
            self.assertIn("unavailable_citation", r["diagnostics"])
            self.assertEqual(r["answer"], CORRECT)

    def test_invalid_review_not_retried(self):
        for bad in ('{"decision":"approve","decision":"approve"}', "{}", "approve",
                    '{"decision":"partial","outcome":"partial"}', '{"outcome":"answered"}',
                    '{"decision":"approve","issues":[1]}', '{"decision":"revise"}', YES+" and more"):
            with self.subTest(bad=bad):
                r = self.execute(WRONG, bad)
                self.assertEqual(r["diagnostics"], ["review_invalid"])
                self.assertEqual(len(self.wire.calls), 2)
                self.assertNotIn(WRONG, str(r))

    def test_bad_optional_memory_does_not_erase_answer(self):
        r = self.execute(CORRECT, '{"decision":"approve","memory":null}')
        self.assertEqual(r["answer"], CORRECT)
        self.assertEqual(r["memory_status"], "skipped")

    def test_registry_changed_and_explicit_cancel(self):
        self.assertEqual(skill_version(), skill_version())
        with self.assertRaises(Cancelled):
            self.execute(draft=preview(skill_version="old"))
        def abort():
            if self.wire.calls:
                raise Cancelled()
        with self.assertRaises(Cancelled):
            self.execute(CORRECT, YES, guard=abort)
        self.assertEqual(len(self.wire.calls), 1)

    def test_missing_usage_or_timeout_stops_calls(self):
        for reply, usage in [(TimeoutError(), [500]), (CORRECT, [None]), (" ", [500])]:
            r = self.execute(reply, usage=usage)
            self.assertEqual(r["outcome"], "unavailable")
            self.assertEqual(len(self.wire.calls), 1)
            self.assertNotIn(CORRECT, str(r))

    def test_call_and_token_limits(self):
        r = self.execute(*([tool("get_task")] * 4), CORRECT, YES)
        self.assertEqual(r["answer"], CORRECT)
        self.assertEqual([s["stage"] for s in r["usage"]["stages"]], ["agent"] * 4 + ["draft","review"])
        self.assertNotIn("tools", self.wire.calls[4])
        r = self.execute(CORRECT, usage=[120_000])
        self.assertEqual(r["outcome"], "unavailable")
        self.assertEqual(r["usage"]["calls"], 1)

    def test_reasoning_and_tool_messages_are_transient(self):
        r = self.execute(tool("consult_skill", name="cost_analysis"), CORRECT, YES)
        self.assertIn("transient-only", str(self.wire.calls[1]))
        self.assertNotIn("transient-only", str(r) + str(self.wire.calls[2]))
        feedback = json.loads(self.wire.calls[1]["messages"][-1]["content"])
        self.assertEqual(feedback["result"]["method"], load_skills()["cost_analysis"])
        self.assertNotIn("method", packet(self.wire.calls[2]))

    def test_invalid_reference_triggers_repair_even_when_reviewer_missed_it(self):
        r = self.execute("文字〔E9〕〔E10〕", YES, CORRECT, YES)
        self.assertEqual(packet(self.wire.calls[1])["citation_issues"], ["E9", "E10"])
        self.assertEqual(r["answer"], CORRECT)
        self.assertIn("unavailable_citation", r["diagnostics"])

    def test_chinese_short_terms_long_text_and_fragment_access(self):
        src = "甲" * 14_400 + "月费10元"
        d = preview(documents=[doc("E5", src)])
        self.assertEqual(preview_access(d)["partial"], ["E5"])
        answer = "月费10元。〔E5.9〕"
        result = self.execute(tool("search_memory", query="月费"), tool("read_evidence", source="E5.9"),
                              answer, YES, draft=d)
        self.assertNotIn("月费10元", str(packet(self.wire.calls[0])))
        self.assertIn("E5.9", self.wire.calls[1]["messages"][-1]["content"])
        self.assertIn("月费10元", self.wire.calls[2]["messages"][-1]["content"])
        self.assertEqual(result["citations"][0]["start"], 14_400)
        self.assertIn("月费10元", str(packet(self.wire.calls[-1])))
        r = self.execute(answer, YES, answer, YES, draft=d)
        self.assertEqual(r["outcome"], "unavailable")

    def test_image_direct_or_on_demand_both_audited(self):
        images = [doc(f"E{n}", f"data:image/png;base64,test{n}", "image") for n in range(1, 5)]
        d = preview(documents=images)
        self.assertEqual(preview_access(d)["on_demand"], ["E4"])
        answer = "页面显示已关闭。〔E4〕"
        r = self.execute(tool("inspect_image", source="E4"), answer, YES, draft=d)
        self.assertNotIn("test4", str(self.wire.calls[0]))
        for msg in self.wire.calls[1:]:
            for image in images:
                self.assertIn(image["content"], str(msg))
        self.assertNotIn("test4", str(r))
        self.assertEqual(r["citations"][0]["kind"], "image")

    def test_authorized_web_tail_uses_only_remaining_direct_space(self):
        tail = "取消前已发出的指令仍有效。"
        page = doc("W1_1", "甲" * 7000 + tail, "web")
        question = doc("U2", "现在关闭能拦下这次扣款吗？", "user", 2)
        d = preview(number=2, message=question["content"], documents=[question, page])
        answer = "不保证拦截，已发出的指令仍有效。〔W1_1.4〕"
        self.assertEqual(preview_access(d)["partial"], [])
        result = self.execute(answer, YES, draft=d)
        self.assertEqual(result["answer"], answer)
        for body in self.wire.calls:
            self.assertIn(tail, packet(body)["documents"][1]["text"])
        self.assertEqual(result["usage"]["web"]["http"], 0)
        d["documents"].append(doc("E1", "乙" * 4500, turn=2))
        self.assertEqual(preview_access(d)["partial"], ["W1_1"])
        self.execute("还需核对。", YES, draft=d)
        self.assertNotIn(tail, str(packet(self.wire.calls[0])))

    def test_long_mixed_history_keeps_room_for_search_and_read(self):
        question = "回看最早一轮的目标和期满规则。"
        tail = "期满后还能查看三天。"
        originals = [doc("U50", question, "user", 50)]
        for n in (1,48,49):
            originals += [doc("U"+str(n), "用户选择", "user", n),
                          doc(f"E{2*n-1}", "甲"*7200 + tail if n==1 else "乙"*2600, turn=n),
                          doc(f"E{2*n}", "丙"*2600, turn=n)]
        d = preview(number=50, message=question, documents=originals)
        a = "期满后可查看三天〔E1.5〕。"
        r = self.execute(tool("search_memory", query="期满"), tool("read_evidence", source="E1.5"),
                         a, YES, draft=d)
        self.assertEqual(r["answer"], a)
        first, last = packet(self.wire.calls[0]), packet(self.wire.calls[-1])
        self.assertNotIn(tail, str(first))
        self.assertIn("E1", first["incomplete_sources"]["partial"])
        self.assertEqual(first["incomplete_sources"]["unread"], preview_access(d)["on_demand"])
        self.assertIn(tail, str(last))
        self.assertNotIn("E1", last["incomplete_sources"].get("partial", []))
        self.assertEqual(last["incomplete_sources"], r["incomplete_sources"])

    def test_no_silent_draft_if_budget_cannot_even_start_reading(self):
        question = "甲"*24000
        d = preview(message=question, documents=[
            doc("U1", question, "user"), doc("E1", "乙"*7200), doc("E2", "丙"*7200)])
        r = self.execute(draft=d)
        self.assertFalse(self.wire.calls)
        self.assertIn("insufficient_tokens", r["diagnostics"])
        self.assertIn("incomplete_sources", r["diagnostics"])
        self.assertEqual(r["outcome"], "unavailable")
        self.assertIn("减少所选历史", r["answer"])

    def test_long_pasted_request_has_one_complete_copy_and_keeps_its_citation(self):
        question = "甲"*10000
        d = preview(number=2, message=question, documents=[
            doc("U2", question, "user", 2), doc("E1", "乙"*8100, turn=2), doc("U1","上轮原话","user")])
        answer = "本轮计划见〔U2〕。"
        r = self.execute(answer, YES, draft=d)
        self.assertEqual(r["citations"][0]["source_id"], "U2")
        for body in self.wire.calls:
            p = packet(body)
            self.assertEqual(p["request"], question)
            self.assertEqual(str(p).count(question), 1)
            self.assertEqual(p["documents"][0]["text_ref"], "request")
            self.assertEqual(p["documents"][-1]["text"], "上轮原话")

    def test_limits_after_search_disclose_unread_sources_to_both_roles(self):
        d = preview(documents=[doc("E1","甲"*8000)])
        r = self.execute(*([tool("get_task")] * 4), "还需核对后文。", YES, draft=d)
        self.assertIn("investigation_stopped_call_limit", r["diagnostics"])
        self.assertEqual(r["usage"]["calls"], 6)
        for body in self.wire.calls[-2:]:
            self.assertEqual(packet(body)["incomplete_sources"], {"partial":["E1"]})

    def test_memory_search_returns_only_visible_original_locators(self):
        history = {"facts": [{"statement": "每月收费由旧规则给出", "sources": ["E1"],
                              "id": "F1", "status": "disputed"}]}
        self.execute(tool("search_memory", query="收费"), CORRECT, YES, draft=preview(memory=history))
        matches = json.loads(self.wire.calls[1]["messages"][-1]["content"])["result"]["matches"]
        self.assertEqual([(m["source"], m["status"]) for m in matches], [("E1", "disputed")])

    def test_cost_workflow_both_roles_see_originals_and_correction_not_old_totals(self):
        # This is an offline check on packets and source attribution. Arithmetic
        # quality is assessed separately using a real model.
        session = memory.init(dict(id="offline", turns=[]))

        def step(message, material, answer, outcome, memo=None):
            fields = dict(message=message, demo=False, recipient="offline",
                          history_selection=[t["number"] for t in session["turns"]])
            docs = [dict(kind="text", label="价目", content=material)] if material else []
            scope = dict(web=False)
            draft = {**fields, **memory.view(session, fields, docs, scope), "scope": scope, "materials": docs}
            receipt = dict(decision="approve", outcome=outcome, memory=memo or {})
            result = self.execute(answer, json.dumps(receipt, ensure_ascii=False), draft=draft)
            self.assertEqual((result["answer"], result["outcome"]), (answer, outcome))
            primary, review = map(packet, self.wire.calls)
            self.assertEqual(primary["documents"], review["documents"])
            self.assertEqual(primary["memory"], review["memory"])
            self.assertEqual(primary["request"], review["request"])
            self.assertEqual(review["candidate"], answer)
            memory.commit(session, draft, result)
            return primary

        step("用八个月多少钱？", "前三个月每月16元，之后收标准月费。", "小计48元〔E1〕，请补标准价。", "partial",
             {"facts": [{"statement": "计划八个月", "sources": ["U1"], "kind": "choice"}]})
        p = step("继续算", "标准月费27元。", "合计183元〔U1〕〔E1〕〔E2〕", "answered",
                 {"facts": [{"statement": "标准月费27元", "sources": ["E2"]}]})
        self.assertNotIn("48元", str(p))
        self.assertEqual({d["id"] for d in p["documents"]}, {"U1", "U2", "E1", "E2"})
        conflict = deepcopy(session)
        memory.change(session, dict(action="correct", task_id=session["active_task"], source_id="E2",
                                    old="27元", new="29元", basis="重看标价"))
        p = step("再算", None, "按更正合计193元〔U1〕〔E1〕〔E2〕〔C1〕", "answered")
        seen = {d["id"]: d for d in p["documents"]}
        self.assertEqual(seen["E2"]["text"], "标准月费███。")
        self.assertEqual([seen["C1"][k] for k in ("corrects", "offset", "text", "basis")],
                         ["E2", 4, "29元", "重看标价"])
        self.assertNotIn("27元", str(p))
        self.assertNotIn("183元", str(p))
        step("改成四个月", None, "四个月77元〔U4〕〔E1〕〔C1〕", "answered",
             {"facts": [{"statement": "改用四个月", "sources": ["U4"], "kind": "choice", "replaces": "F1"}]})
        p = step("现在还没决定三个月还是六个月", None, "请确认采用几个月？", "clarification")
        self.assertIn("改用四个月", str(p["memory"]))
        self.assertNotIn("计划八个月", str(p["memory"]))
        self.assertIn("没决定", p["request"])
        session = conflict
        p = step("这是另一版", "标准月费29元", "两版本价格不同〔E2〕〔E3〕，适用哪一版？", "partial",
                 {"facts": [{"statement": "版本不明", "sources": ["E2", "E3"], "status": "disputed"}]})
        self.assertNotIn("C1", str(p["documents"]))
        p = step("再看看", None, "请确认适用版本。", "clarification")
        self.assertEqual(p["memory"]["facts"][-1]["status"], "disputed")

    def test_time_and_observation_evidence_also_reach_repair_and_recheck(self):
        image = dict(doc("E2", "data:image/png;base64,page", "image", 2), page=4,
                     mode="after", same_subscription=True, later_observation=False,
                     observed_at="2026-10-04", captured_at="2026-10-05")
        d = preview(number=2, mode="after", same_subscription=True, later_observation=False,
                    documents=[image], memory={"notices": ["先后未知"]})
        self.execute("初稿", REVISE, "修订稿〔E2〕", YES, draft=d)
        for body in self.wire.calls:
            p = packet(body)
            self.assertTrue(p["same_subscription"])
            self.assertFalse(p["later_observation"])
            self.assertEqual(p["memory"]["notices"], ["先后未知"])
            for key in ("observed_at", "page", "later_observation", "same_subscription"):
                self.assertEqual(p["documents"][0][key], image[key])
            self.assertNotIn("captured_at", p["documents"][0])
            self.assertNotIn(image["captured_at"], str(body))
        self.assertEqual(image["captured_at"], "2026-10-05")

    def test_local_capture_time_hidden_in_tool_continuations_and_fallback_draft(self):
        captured = "2038-06-15T12:34:56Z"
        history = [
            doc("U1", "查看关闭时的页面", "user"),
            doc("E1", "甲" * 7200 + "页面时间为 2026-11-21"),
            dict(doc("W1_1", "公开说明", "web"), retrieved_at="2026-11-22"),
            *(doc(f"E{n}", f"data:image/png;base64,page{n}", "image") for n in range(2, 6)),
        ]
        for item in history:
            item["captured_at"] = captured
        draft = preview(documents=history, number=2)
        original = deepcopy(draft)
        self.assertEqual(preview_access(draft)["on_demand"], ["E5"])
        read = response(("search_memory", {"query":"页面时间"}),
                        ("read_evidence", {"source":"E1.5"}),
                        ("read_evidence", {"source":"W1_1"}),
                        ("inspect_image", {"source":"E5"}))
        answer = "页面时间为 2026-11-21。〔E1.5〕"
        r = self.execute(read, *([tool("get_task")] * 3), answer, YES, draft=draft)
        self.assertEqual(r["answer"], answer)
        self.assertEqual([packet(b)["phase"] for b in self.wire.calls[-2:]], ["draft", "review"])
        tools = [json.loads(m["content"])["result"] for m in self.wire.calls[1]["messages"]
                 if m["role"] == "tool"]
        self.assertEqual(tools[0]["matches"][0]["source"], "E1.5")
        self.assertIn("2026-11-21", str(tools[1]))
        self.assertEqual(tools[2]["retrieved_at"], "2026-11-22")
        self.assertTrue(tools[3]["image_attached"])
        self.assertNotIn(captured, str(self.wire.calls))
        self.assertEqual(draft, original)

    def test_reviewer_plain_problem_is_useful(self):
        r = self.execute(WRONG, '{"decision":"revise","issues":["请核对两个月的费用"]}', CORRECT, YES)
        self.assertEqual(r["answer"], CORRECT)
        self.assertEqual(r["review"]["revision"], 2)

    def test_unauthorized_ids_and_urls_never_become_network_requests(self):
        bad = response(("read_evidence", {"source":"not-authorized"}), ("read_webpage", {"link":"outside"}),
                       ("search_web", {"fields":["secret"]}),
                       ("consult_skill", {"name":"../../outside"}))
        r = self.execute(bad, CORRECT, YES)
        self.assertEqual(len(r["tool_errors"]), 4)
        self.assertEqual(self.web.queries + self.web.pages, [])
        self.assertNotIn("secret", str(r))
        self.assertEqual(r["answer"], CORRECT)

    def test_web_approval_and_source_binding(self):
        draft = preview(scope={"web": True, "service": "示例平台", "topics":["取消"]})
        search = tool("search_web", fields=["topic1"])
        page = tool("read_webpage", link="L1")
        attempts = []
        r = self.execute(search, page, "普通会员可用到期。〔W1_1〕", YES, draft=draft,
                         approve=lambda request: attempts.append(request) or True)
        self.assertEqual(self.web.queries, ["示例平台 取消"])
        self.assertEqual(self.web.pages, [self.web.url])
        self.assertEqual(attempts[0]["kind"], "domain")
        self.assertEqual(r["sources"][0]["id"], "W1_1")
        self.assertEqual(r["citations"][0]["label"], "W1_1")
        self.assertIn("普通会员到期结束", str(packet(self.wire.calls[-1])))
        self.assertNotIn("L1", str(packet(self.wire.calls[-1])))

    def test_web_denial_cannot_be_repeated(self):
        draft = preview(scope={"web": True, "service": "示例平台"})
        attempts = []
        extra = tool("request_search", fields=["service"], extra_topic="取消")
        r = self.execute(extra, extra, "可以补充对应条款吗？", YES, draft=draft,
                         approve=lambda request: attempts.append(request) or False)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(self.web.queries, [])
        self.assertEqual(len(r["tool_errors"]), 2)
