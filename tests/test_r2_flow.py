"""Boundary and transfer tests using real R2 planning and isolated review packets."""
from copy import deepcopy
import json
import unittest

from agent.budget import Budget
from agent.demo import reply
from agent.runtime_r2 import R2Turn
from agent.state import R2
from tests.acceptance.scenarios import FakeClock, ScriptedTransport

MESSAGE = "连续使用四个月要交多少钱？请解释。"
MATERIAL = "乐器课堂每月19元。无其他费用。"
PLAN = {"question":{"intent":"四个月费用","anchors":[{"id":"E1","quote":MESSAGE}]},
        "horizon":{"id":"E1","quote":"连续使用四个月"},"explanation":"requested",
        "currency":"CNY","goal":"period_cost","charges":[{
            "kind":"recurring","basis":"month","price":{"id":"E2","quote":"每月19元"},
            "scope_refs":[{"id":"E2","quote":"无其他费用"}]}]}
DRAFT = {"answers":[{"question":{"id":"Q1"},"plan_id":"P1",
                     "claims":[{"text":"四个月的总额为76元。","uses":["P1.K2"]}]}]}


def decision(explanation=True, *, fee_checks=True):
    packet = dict(goals=[dict(id="Q1", status="complete")], issues=[], confirmed_changes=[1],
                  decisions=[dict(id=f"C{n}", verdict="SUPPORTED") for n in range(1,4 if explanation else 3)])
    if fee_checks:
        packet["fee_checks"] = [dict(plan_id="P1", items=[dict(line="C1",ref="R2",scope_refs=["R3"])],
                                     excluded=[],unresolved=[])]
    return reply(packet)


def turn(*steps, spent=0, message=MESSAGE, material=MATERIAL):
    budget = Budget(clock=FakeClock())
    for _ in range(spent):
        budget.before("review", [], [])
        budget.record({"usage":{"total_tokens":10}})
    wire = ScriptedTransport(*steps)
    task = dict(task_id="r2", number=1, user_source_id="ask", task_revision=0,
                questions=[], facts=[], same_subscription=True)
    run = R2Turn(client=wire.client_factory(), task=task, message=message,
                 materials=[dict(version=1,source_id="doc",label="公开示例",kind="text",content=material)],
                 history=[],mode="normal",scope={},budget=budget,progress=lambda *a:None,
                 guard=lambda:None,approve=None)
    return run, wire


class Flow(unittest.TestCase):
    def test_three_slots_explanation_then_independent_review(self):
        run, wire = turn(reply(tool="calculate_plan",args=PLAN),reply(DRAFT),decision(),spent=3)
        result=run.run()
        self.assertEqual(result["status"],"complete",result["diagnostics"])
        self.assertEqual(len(wire.sent),3)
        for request in (wire.sent[0], wire.sent[-1]):
            self.assertEqual(json.loads(request["messages"][1]["content"])["contract_version"], R2)
        self.assertIn("总额为76元",result["answer"])
        self.assertEqual(result["claims"][-1]["depends_on"],["C2"])
        self.assertEqual(len(wire.sent[-1]["messages"]),2)
        self.assertNotIn("tools",wire.sent[-1])
        self.assertNotIn("coverage.by",str(wire.sent[-1]))

    def test_two_slots_review_table_and_leave_requested_explanation_open(self):
        run, wire=turn(reply({**PLAN,"output":"fees_only"}),decision(False),spent=4)
        result=run.run()
        self.assertEqual(len(wire.sent),2)
        self.assertEqual(result["status"],"partial")
        self.assertEqual(result["claims"][-1]["calculation"]["value"],"76")
        self.assertEqual(result["issues"][0]["path"],"explanation")

    def test_one_slot_reviews_an_existing_plan_without_resuming_investigation(self):
        run, wire = turn(decision(False),spent=5)
        tools=run.tools
        tools.task.begin()
        name, args=tools.prepare("calculate_plan",deepcopy(PLAN))
        signature=tools.preflight(name,args)
        tools.task.accept()
        tools.execute(name,args,signature)
        result=run.run()
        self.assertEqual(len(wire.sent),1)
        self.assertEqual(json.loads(wire.sent[0]["messages"][1]["content"])["phase"],"review")
        self.assertEqual(result["claims"][-1]["calculation"]["value"],"76")

    def test_no_plan_and_fewer_than_two_slots_cannot_start(self):
        for used in (5,6):
            run, wire=turn(spent=used)
            result=run.run()
            self.assertFalse(wire.sent)
            self.assertEqual(result["status"],"unverified")

    def test_missing_usage_or_stop_line_prevents_the_next_call(self):
        for usage in (None,{"total_tokens":120000}):
            run, wire=turn({**reply(tool="calculate_plan",args=PLAN),"usage":usage})
            result=run.run()
            self.assertEqual(len(wire.sent),1)
            self.assertFalse(result["claims"])

    def test_only_approved_line_survives_missing_fee_receipt(self):
        run, wire=turn(reply(tool="calculate_plan",args=PLAN),reply(DRAFT),decision(fee_checks=False))
        result=run.run()
        self.assertEqual([row["id"] for row in result["claims"]],["C1"])
        self.assertNotIn("总额为76元",result["answer"])

    def test_change_domain_and_only_change_rights_for_one_role(self):
        for role in ("团体付款人","受邀成员"):
            message="取消后我还能进入课室吗？"
            source=role+"可在本期继续进入课室。"
            answer=role+"在本期仍可进入课室。"
            args={"answers":[{"question":{"intent":"课室使用","anchors":[{"id":"E1","quote":message}]},
                              "claims":[{"text":answer,"refs":[{"id":"E2","quote":source}]}]}]}
            run, wire=turn(reply(args),reply({"goals":[{"id":"Q1","status":"complete"}],
                "decisions":[{"id":"C1","verdict":"SUPPORTED"}],"issues":[]}),message=message,material=source)
            result=run.run()
            self.assertEqual(result["answer"],answer)
            self.assertEqual(result["claims"][0]["evidence"][0]["quote"],source)

    def test_rejected_batch_does_not_register_an_orphan_question(self):
        bad=reply(tool="calculate_plan",args=PLAN)
        bad["choices"][0]["message"]["tool_calls"].extend(
            reply(tool="read_document",args={"id":"E2"},number=2)["choices"][0]["message"]["tool_calls"])
        run, wire=turn(bad,TimeoutError())
        result=run.run()
        self.assertFalse(result["questions"])
        self.assertFalse(result["actions"])
        self.assertFalse(result["state"]["task_delta"]["fact_changes"])

    def test_unbound_sibling_cannot_erase_an_independent_answer(self):
        ask = "关闭续费后还能进入课室吗？"
        source = "本期仍可进入课室。"
        for bad in ({"text": "下期免费。"}, {"text": "下期免费。", "uses": ["P7.K1"]}):
            with self.subTest(bad=bad):
                args = {"answers": [{"question": {"intent": "课室使用",
                        "anchors": [{"id": "E1", "quote": ask}]},
                        "claims": [bad, {"text": source, "refs": [{"id": "E2", "quote": source}]}]}]}
                review = {"goals": [{"id": "Q1", "status": "partial"}],
                          "decisions": [{"id": "C1", "verdict": "SUPPORTED"}], "issues": []}
                run, wire = turn(reply(args), reply(review), spent=4, message=ask, material=source)
                result = run.run()
                self.assertEqual(result["answer"], source)
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["issues"][0]["code"], "missing_binding")
                self.assertEqual(len(wire.sent), 2)
