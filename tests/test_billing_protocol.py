"""Regressions for fee tool calls, independent review and optional explanations."""
import json
import unittest
from copy import deepcopy

from agent.demo import reply
from agent.tools import PLAN_TOOL
from tests.acceptance import billing_cases as samples
from tests.test_billing_runtime import execute, propose, submit, amounts, OK, NO
from tests.test_interfaces_v2 import group
from tests.test_runtime_v2 import Model, claim, verdict


def rate_plan():
    args = samples.proposal("C6")
    args["charges"][0]["stages"] = [{"price": "low", "duration_ref": "intro"}, {"price": "rate"}]
    return args


def feedback(client, call_index=1):
    return json.loads(client.calls[call_index][0][-1]["content"])


def decide(keys, *, missing=None, denied=()):
    return reply({"verdicts": [{"id": k, "verdict": NO if k in denied else OK} for k in keys],
                  "retry": False, "missing": missing or []})


class StageProtocol(unittest.TestCase):
    def test_model_sees_no_magic_length_and_can_submit_only_plan_id(self):
        stage = PLAN_TOOL[1]["properties"]["charges"]["items"]["properties"]["stages"]["items"]
        self.assertNotIn("length", stage["properties"])
        self.assertIn("duration_ref", stage["properties"])
        self.assertEqual(stage["required"], ["price"])
        for terminal in (reply({"plan_id": "P1"}), reply(tool="submit_answer", args={"plan_id": "P1"})):
            result = execute(Model(propose(rate_plan()), terminal, verdict(OK, OK, OK)))
            self.assertTrue(result["review_complete"])
            self.assertEqual(amounts(result), ["27", "75", "102"])

    def test_remaining_is_an_ordinary_reference_name(self):
        args = rate_plan()
        args["refs"]["remaining"] = args["refs"].pop("rate")
        args["charges"][0]["stages"][-1] = {"price": "remaining"}
        result = execute(Model(propose(args), submit(), verdict(OK, OK, OK)))
        self.assertEqual(amounts(result), ["27", "75", "102"])

    def test_price_as_duration_has_targeted_feedback(self):
        args = rate_plan()
        args["refs"]["later"] = {"id": "E2", "quote": "之后每月25元"}
        args["charges"][0]["stages"][1]["duration_ref"] = "later"
        client = Model(propose(args), propose(rate_plan()), submit(), verdict(OK, OK, OK))
        result = execute(client)
        obs = feedback(client)
        self.assertEqual(obs["path"], "charges[0].stages[1].duration_ref")
        self.assertIn("duration_ref", obs["rejected"])
        self.assertEqual(obs["next"], "revise_args")
        self.assertEqual(amounts(result), ["27", "75", "102"])

    def test_mixed_call_then_argument_fix_still_has_review_reserve(self):
        mixed = group(reply(tool="consult_skill", args={"name": "cost_analysis"}), propose(rate_plan()))
        bad = rate_plan()
        bad["charges"][0]["stages"][0]["duration_ref"] = "use"
        client = Model(mixed, propose(bad), propose(rate_plan()), submit(), verdict(OK, OK, OK))
        result = execute(client)
        self.assertEqual(result["actions"], ["calculate_plan"])
        self.assertEqual([feedback(client, n)["retry_kind"] for n in (1, 2)], ["invocation", "argument"])
        self.assertEqual(result["usage"]["calls"], 5)
        self.assertEqual(amounts(result), ["27", "75", "102"])
        self.assertTrue(result["review_complete"])

    def test_invalid_repeat_does_not_restart_the_correction_allowance(self):
        bad = rate_plan()
        bad["refs"]["low"]["value"] = "77"
        client = Model(propose(bad), propose(deepcopy(bad)), reply({"claims": [], "gaps": ["price"]}),
                       decide(["G1"]))
        result = execute(client)
        self.assertFalse(amounts(result))
        self.assertFalse(client.calls[2][1]["tools"])
        self.assertEqual(feedback(client, 1)["next"], "revise_args")
        prior = [json.loads(m["content"]) for m in client.calls[2][0] if m["role"] == "tool"]
        self.assertEqual(prior[-1]["next"], "use_evidence")

    def test_recalculation_limit_after_two_valid_proposals(self):
        first = rate_plan()
        first.pop("coverage_refs")
        another = rate_plan()
        another["charges"][0]["label"] = "月费"
        result = execute(Model(propose(first), propose(rate_plan()), propose(another),
                               submit(key="P2", direct=True), verdict(OK, OK, OK)))
        self.assertIn("denied_plan_limit", result["diagnostics"])
        self.assertEqual(result["actions"], ["calculate_plan", "calculate_plan"])
        self.assertEqual(amounts(result), ["27", "75", "102"])

    def test_legacy_call_migrates_only_unambiguous_lengths(self):
        old = rate_plan()
        old["charges"][0]["stages"] = [{"price":"low", "length":"intro"},
                                          {"price":"rate", "length":"remaining"}]
        migrated = execute(Model(propose(old), submit(), verdict(OK, OK, OK)))
        self.assertEqual(amounts(migrated), ["27", "75", "102"])
        old["refs"]["remaining"] = old["refs"]["use"]
        client = Model(propose(old), propose(rate_plan()), submit(), verdict(OK, OK, OK))
        result = execute(client)
        self.assertEqual(feedback(client)["code"], "invalid_stage")
        self.assertEqual(result["actions"], ["calculate_plan"])

    def test_bad_parameter_does_not_consume_first_accepted_plan(self):
        from agent.budget import Budget
        from agent.tools import Tools
        from agent.evidence import Ledger
        from tests.acceptance import scenarios
        data = samples.case_input("C6")
        tools = Tools(Ledger(data["message"], data["materials"], [], "normal"),
                      {}, lambda: None, None, Budget(), scenarios.NoWeb(), lambda *_: None, billing=True)
        tools.plan_feedback({"next":"revise_args","code":"mixed_plan"})
        tools.plan_feedback({"next":"revise_args","code":"invalid_stage"})
        self.assertEqual(tools.plan_attempts, 0)
        self.assertEqual(tools.plan_retries, {"invocation","argument"})
        self.assertEqual(tools.execute("calculate_plan", rate_plan())["plan_id"], "P1")
        self.assertEqual(tools.plan_attempts, 1)
        self.assertEqual(tools.execute("calculate_plan", {**rate_plan(), "gaps": ["price"]})["plan_id"], "P2")

    def test_misleading_extra_price_cannot_patch_evidence(self):
        erroneous = rate_plan()
        erroneous["refs"]["low"]["value"] = "27"
        result = execute(Model(propose(erroneous), propose(erroneous),
                               reply({"plan_id": "P1"})))
        self.assertFalse(result["claims"])
        self.assertFalse(result["review_complete"])
        self.assertEqual(result["billing_review"]["status"], "none")


class ReviewSeparation(unittest.TestCase):
    def correction(self, *notes, decision):
        return execute(Model(propose(samples.proposal("F2")), submit(*notes), decision), case="F2")

    def test_corrected_item_and_previous_value_in_extra_note_are_omitted(self):
        note = claim("本次月费按你的更正取30元，原结账页所载25元不再沿用。", "新值 月费30元")
        other = {"text": "除月费外其他条件不变，仍为新开通时另收一次性开通费。",
                 "refs": [{"id":"E1", "quote":"只更正月费，其他条件不变"},
                          {"id":"E3", "quote":"另收一次性开通费25元"}]}
        result = self.correction(note, other, decision=decide(["C2", "C3", "C4", "C5"]))
        self.assertNotIn(note["text"], result["answer"])
        self.assertIn(other["text"], result["answer"])
        self.assertEqual(amounts(result), ["30", "25", "55"])
        self.assertTrue(result["review_complete"])
        self.assertEqual(result["gaps"], [])
        self.assertEqual(result["telemetry"]["stages"]["omitted_explanation"], 1)
        self.assertEqual(result["billing_review"]["status"], "approved")
        self.assertTrue(all(samples.score(result, "F2").values()))

    def test_hidden_explanation_cannot_supply_a_missing_goal_or_rejected_row(self):
        note = claim("月费由25元改为30元。", "新值 月费30元")
        ids = ["C2", "C3", "C4"]
        for decision in (decide(ids, denied=["C2"]), decide(ids, missing=["还有附加费未说明"]),
                         decide(["C2", "C4"])):
            result = execute(Model(propose(samples.proposal("F2")), submit(note), decision,
                                   submit(key="bad", direct=True)), case="F2")
            self.assertFalse(result["review_complete"])
            self.assertNotIn("55元", result["answer"])
            self.assertNotIn(note["text"], result["answer"])
            self.assertEqual(result["billing_review"]["status"], "incomplete")

    def test_false_prose_is_not_approved_or_substituted_for_a_fee(self):
        for text in ("月费增加到39元。", "首月总共30元。", "已扣款30元。"):
            fake = claim(text, "新值 月费30元")
            result = execute(Model(propose(samples.proposal("F2")), submit(fake),
                                   decide(["C2", "C3", "C4"]), submit(key="bad", direct=True)), case="F2")
            self.assertNotIn(text, result["answer"])
            self.assertFalse(result["review_complete"])
            self.assertIn("invalid_evidence", result["diagnostics"])

    def test_other_explanation_rejected_keeps_approved_table(self):
        unsupported = claim("会员权益保留到下期。", "无其他费用。", "E2")
        result = execute(Model(propose(rate_plan()), submit(unsupported), verdict(NO, OK, OK, OK)))
        self.assertEqual(amounts(result), ["27", "75", "102"])
        self.assertFalse(result["review_complete"])
        self.assertEqual(result["billing_review"]["status"], "approved")
        self.assertNotIn("费用方案未完整", result["answer"])
        self.assertNotIn(unsupported["text"], result["answer"])
        self.assertTrue(result["gaps"])
