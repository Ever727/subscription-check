"""Bounded fee-only turns, partial answers and preservation of independent review."""
import json
import unittest
from copy import deepcopy

from agent.demo import reply
from tests.acceptance import billing_cases
from tests.acceptance.trace import Recorder
from tests.test_billing_runtime import execute, propose, submit, amounts, OK, NO
from tests.test_runtime_v2 import Model, claim, draft, verdict


def partial():
    source = billing_cases.case_input("C6")
    source["materials"][0]["content"] = "起始阶段持续3个月，每月9元。之后按续订页价格。无其他费用。"
    args = billing_cases.proposal("C6")
    args["charges"][0]["stages"].pop()
    args["refs"].pop("rate")
    args["output"] = "fees_only"
    return source, args


def approve(*keys):
    return reply({"verdicts": [{"id": key, "verdict": OK} for key in keys],
                  "missing": [], "retry": False})


class FeeOnlyTurn(unittest.TestCase):
    def test_valid_short_plan_still_uses_independent_review(self):
        args = billing_cases.proposal("C6")
        args["output"] = "fees_only"
        for value in args["refs"].values():
            value.pop("unit", None)
            value.pop("value", None)
        original = deepcopy(args)
        recorder = Recorder("C6", "demo")
        client = Model(propose(args), verdict(OK, OK, OK))
        result = execute(client, recorder=recorder)
        self.assertEqual(args, original)
        self.assertEqual(amounts(result), ["27", "75", "102"])
        self.assertEqual(result["billing_review"]["evidence_status"], "complete")
        self.assertEqual([x["stage"] for x in result["usage"]["stages"]], ["agent", "review"])
        self.assertTrue(result["review_complete"])
        audit = recorder.billing_review(result["usage"])
        self.assertTrue(audit["first_plan_ok"])
        self.assertEqual(audit["direct_reviews"], 1)
        self.assertCountEqual(audit["normalized"], ["price", "price", "horizon", "stage"])
        self.assertNotIn("每月9元", str(result["telemetry"]))
        self.assertFalse(client.calls[1][1]["tools"])

    def test_direct_review_does_not_release_unapproved_amounts(self):
        args = dict(billing_cases.proposal("C6"), output="fees_only")
        for decision in (TimeoutError(), verdict(NO, OK, OK)):
            result = execute(Model(propose(args), decision))
            self.assertFalse(result["review_complete"])
            self.assertNotIn("102元", result["answer"])
            self.assertNotIn("27元", result["answer"])
        self.assertEqual(amounts(result), ["75"])
        self.assertEqual(result["billing_review"]["evidence_status"], "partial")

    def test_missing_independent_goal_still_requires_revision(self):
        args = dict(billing_cases.proposal("C6"), output="fees_only")
        second = dict(args, output="draft")
        note = claim("无其他费用。", "无其他费用。", "E2")
        result = execute(Model(propose(args), verdict(OK, OK, OK, missing=["漏了另一项说明"]),
                               propose(second), submit(note, key="P2"), verdict(OK, OK, OK, OK)))
        self.assertTrue(result["review_complete"])
        self.assertIn(note["text"], result["answer"])
        self.assertEqual(amounts(result), ["27", "75", "102"])
        self.assertEqual(result["usage"]["calls"], 5)

    def test_corrected_only_plan_and_conflicting_row(self):
        args = dict(billing_cases.proposal("F2"), output="fees_only")
        decision = reply({"verdicts": [
            {"id": "C1", "verdict": "CONFLICTING", "opposing_refs": [
                {"id": "E1", "quote": "新值 月费30元"}, {"id": "E3", "quote": "月费25元"}]},
            {"id": "C2", "verdict": OK}, {"id": "C3", "verdict": OK}],
            "missing": [], "retry": False})
        result = execute(Model(propose(args), decision), case="F2")
        self.assertNotIn("55元", result["answer"])
        self.assertEqual(result["billing_review"]["evidence_status"], "conflicting")

    def test_mixed_answer_keeps_claim_and_references(self):
        args = dict(billing_cases.proposal("C6"), output="draft")
        note = claim("无其他费用。", "无其他费用。", "E2")
        result = execute(Model(propose(args), submit(note), verdict(OK, OK, OK, OK)))
        self.assertTrue(result["review_complete"])
        self.assertEqual(result["usage"]["calls"], 3)
        self.assertIn(note["text"], result["answer"])
        self.assertEqual(len(result["claims"]), 4)

    def test_partial_with_targeted_question(self):
        src, args = partial()
        client = Model(propose(args), approve("C1", "C2", "G1"))
        result = execute(client, **src)
        self.assertEqual(amounts(result), ["27", "27"])
        self.assertTrue(result["review_complete"])
        self.assertIn("已知项目小计27元", result["answer"])
        self.assertNotIn("6个月合计", result["answer"])
        self.assertEqual(len(result["gaps"]), 1)
        self.assertIn("第4至第6个月", result["gaps"][0])
        self.assertIn("标准价格", result["gaps"][0])
        self.assertEqual(result["billing_review"]["evidence_status"], "partial")
        self.assertIn(result["gaps"][0], client.calls[-1][0][-1]["content"])

    def test_two_errors_in_one_observation_and_one_correction(self):
        src, valid = partial()
        bad = deepcopy(valid)
        bad["horizon"] = "intro"
        bad["refs"].pop("use")
        bad["coverage_refs"] = ["undeclared"]
        client = Model(propose(bad), propose(valid), approve("C1", "C2", "G1"))
        result = execute(client, **src)
        observation = json.loads(client.calls[1][0][-1]["content"])
        self.assertEqual(observation["next"], "revise_args")
        self.assertEqual([e["code"] for e in observation["errors"]], ["wrong_duration_source", "missing_input"])
        self.assertIn("E1", observation["errors"][0]["candidate_sources"])
        self.assertNotIn("undeclared", str(observation))
        self.assertTrue(result["review_complete"])
        self.assertEqual(result["actions"], ["calculate_plan"])
        self.assertEqual(result["usage"]["calls"], 3)

    def test_one_reminder_precedes_review(self):
        src, args = partial()
        early = {"claims": [], "gaps": ["price"]}
        for message in (reply(early), reply(tool="submit_answer", args=early),
                        draft(claim("每月9元。", "每月9元", "E2"))):
            client = Model(message, propose(args), approve("C1", "C2", "G1"))
            result = execute(client, **src)
            self.assertEqual([s["stage"] for s in result["usage"]["stages"]], ["agent", "agent", "review"])
            self.assertEqual(result["telemetry"]["stages"]["check_partial_plan"], 1)
            self.assertTrue(result["review_complete"])
            self.assertEqual(amounts(result), ["27", "27"])

    def test_quoting_the_tariff_without_requesting_calculation(self):
        src, _ = partial()
        src["message"] = "提到的3个月每月价格原文怎么写的？"
        result = execute(Model(draft(claim("每月9元。", "每月9元", "E2")), verdict(OK)), **src)
        self.assertTrue(result["review_complete"])
        self.assertNotIn("check_partial_plan", result["telemetry"]["stages"])
        self.assertEqual(result["answer"], "每月9元。")

    def test_reminder_does_not_loop_or_override_absent_input(self):
        src, _ = partial()
        for material, n in [(src["materials"], 3), ([], 2)]:
            early = draft(gaps=["price"])
            client = Model(*([early]*(n-1)), approve("G1"))
            result = execute(client, **dict(src, materials=material))
            self.assertEqual(result["usage"]["calls"], n)
            self.assertEqual(result["telemetry"]["stages"].get("check_partial_plan", 0), n-2)
            self.assertEqual(amounts(result), [])
            self.assertEqual(result["billing_review"]["evidence_status"], "insufficient")

    def test_billing_question_cannot_authorize_total(self):
        client = Model(propose(), reply({"plan_id":"P1","gaps":["activation"]}),
                       approve("C1","C2","C3","G1"))
        result = execute(client)
        self.assertNotIn("102元", result["answer"])
        self.assertIn("新开通", result["answer"])

    def test_known_stage_until_end_requires_no_followup(self):
        src, args = partial()
        src["message"] = "我准备连续使用2个月。"
        args["refs"]["use"] = {"id": "E1", "quote": "连续使用2个月"}
        result = execute(Model(propose(args), approve("C1","C2")), **src)
        self.assertEqual(amounts(result), ["18","18"])
        self.assertEqual(result["gaps"], [])
        self.assertTrue(result["review_complete"])

    def test_coverage_unknown_not_missing_later_rate(self):
        src = billing_cases.case_input("C6")
        src["materials"][0]["content"] = "起始阶段持续3个月，每月9元。之后每月25元。"
        args = dict(billing_cases.proposal("C6"), output="fees_only")
        args.pop("coverage_refs")
        args["refs"].pop("scope")
        result = execute(Model(propose(args), verdict(OK, OK, OK)), **src)
        self.assertEqual(amounts(result), ["27", "75", "102"])
        self.assertIn("小计", result["answer"])
        self.assertFalse(result["gaps"])
        self.assertEqual(result["billing_review"]["evidence_status"], "partial")
        self.assertNotIn("check_coverage", result["telemetry"]["stages"])

    def test_waiver_does_not_supply_overall_coverage(self):
        src = billing_cases.case_input("C6")
        src["message"] = "我只续订，连续使用3个月，合计多少？"
        src["materials"][0]["content"] = "月费16元。首次新开通收开通费9元，续订不收开通费。无其他费用。"
        args = dict(output="fees_only", goal="period_cost", currency="CNY", horizon="use",
                    refs={"use": dict(id="E1", quote="连续使用3个月"),
                          "rate": dict(id="E2", quote="月费16元"),
                          "waiver": dict(id="E2", quote="续订不收开通费")},
                    charges=[dict(kind="recurring", price="rate", basis="month")],
                    coverage_refs=["waiver"])
        revised = deepcopy(args)
        revised["refs"]["scope"] = dict(id="E2", quote="无其他费用")
        revised.update(coverage_refs=["scope"], condition_refs=["waiver"])
        model = Model(propose(args), propose(revised), verdict(OK, OK))
        result = execute(model, **src)
        obs = json.loads(model.calls[1][0][-1]["content"])
        self.assertEqual(obs["check_coverage"], ["E2"])
        self.assertEqual(obs["rows"][-1]["role"], "subtotal")
        self.assertNotIn("无其他费用", str(obs))
        self.assertEqual(result["telemetry"]["stages"]["check_coverage"], 1)
        self.assertIn("连续使用3个月合计48元", result["answer"])
        self.assertEqual(result["claims"][-1]["calculation"]["billing"]["role"], "total")
        self.assertEqual(result["billing_review"]["evidence_status"], "complete")
        self.assertEqual(result["usage"]["calls"], 3)
        unchanged = execute(Model(propose(args), submit(), verdict(OK, OK)), **src)
        self.assertIn("小计48元", unchanged["answer"])
        self.assertEqual(unchanged["claims"][-1]["calculation"]["billing"]["role"], "subtotal")
        # Without a matching range statement or with only a question, no hint is warranted.
        for suffix in ("", "是否无其他费用？"):
            src["materials"][0]["content"] = "月费16元。首次新开通收开通费9元，续订不收开通费。" + suffix
            result = execute(Model(propose(args), verdict(OK, OK)), **src)
            self.assertIn("小计48元", result["answer"])
            self.assertNotIn("check_coverage", result["telemetry"]["stages"])

    def test_coverage_check_never_consumes_reserved_review_slot(self):
        args = dict(billing_cases.proposal("C6"), output="fees_only")
        args.pop("coverage_refs")
        args["refs"].pop("scope")
        client = Model(reply(tool="list_evidence", args={}),
                       reply(tool="read_evidence", number=2, args={"id":"E2"}),
                       reply(tool="read_evidence", number=3, args={"id":"E1"}),
                       propose(args), verdict(OK, OK, OK))
        result = execute(client)
        self.assertTrue(result["review_complete"])
        self.assertIn("小计102元", result["answer"])
        self.assertEqual(result["usage"]["calls"], 5)
        self.assertNotIn("check_coverage", result["telemetry"]["stages"])
