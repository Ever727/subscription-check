"""V2.5 publication checks against real compiler rows and frozen synthetic reviews."""
from copy import deepcopy
import json
import unittest

from agent.billing import build_plan
from agent.budget import Budget
from agent.demo import reply
from agent.evidence import Ledger
from agent.plan_inputs import normalize_plan
from agent.publication import adapt_plan, publish
from agent.review_v25 import InvalidReview
from agent.runtime_v25 import run_turn
from tests.acceptance.billing_cases import case_input, proposal
from tests.test_runtime_v2 import Model


def question(n, text):
    return {"id": f"Q{n}", "intent": text, "anchors": [{"id": "E1", "quote": text}]}


def coverage(n, by, state="answered"):
    return {"target": f"Q{n}", "state": state, "by": by}


def support(*items):
    return [{"id": name, "verdict": "SUPPORTED"} for name in items]


def issue(code, targets, affected, **kwargs):
    return {"code": code, "targets": targets, "affected": affected, "sources": [],
            "next": "ask_user", **kwargs}


def mixed():
    return {
        "questions": [question(1, "本期权益还在吗"), question(2, "收藏保留吗")],
        "claims": [{"id": "C1", "text": "本期仍可使用。", "targets": ["Q1"], "refs": ["R1"]}],
        "gaps": [{"id": "G1", "targets": ["Q2"], "field": "terms", "need": "未经核实的文字"}],
        "refs": {"R1": {"id": "E2", "quote": "订阅本期内有效", "version": 1, "offset": 0}},
        "review": {"decisions": support("C1", "G1"),
                   "coverage": [coverage(1, ["C1"]), coverage(2, ["G1"], "waiting")],
                   "issues": [issue("missing_source", ["Q2"], ["G1"])]}}


def billing():
    data = case_input("C2")
    ledger = Ledger(data["message"], data["materials"], [], "normal")
    args, errors = normalize_plan(ledger, proposal("C2"))
    assert not errors
    plan = build_plan(ledger, args, "P1")
    refs = {f"R{n}": ledger.citation(cite) for n, cite in enumerate(args["refs"].values(), 1)}
    claims, desc = adapt_plan(plan, targets=["Q1"], refs=refs, scope_refs=["R5"])
    packet = mixed()
    packet.update(claims=claims, plans=[desc], refs=refs)
    packet["questions"][0] = question(1, "这两个月的总额")
    review = packet["review"]
    review.update(decisions=support("C1", "C2", "G1"),
                  fee_checks=[{"plan_id": "P1", "items": [{"ref": "R3", "line": "C1", "scope_refs": ["R5"]}],
                               "excluded": [], "unresolved": []}])
    review["coverage"][0]["by"] = ["C1", "C2"]
    return packet


def states(result):
    return [q["state"] for q in result["questions"]]


def released(result):
    return [c["id"] for c in result["claims"]]


class ReceiptTests(unittest.TestCase):
    def test_approved_answer_and_prompt_are_separate_per_target(self):
        packet = mixed()
        before = deepcopy(packet)
        result = publish(**packet)
        self.assertEqual(packet, before)
        self.assertEqual(states(result), ["answered", "waiting"])
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["review_complete"])
        self.assertEqual(result["review_status"], "complete")
        self.assertEqual(result["claims"][0]["evidence"], [packet["refs"]["R1"]])
        self.assertEqual(result["gap_items"][0]["targets"], ["Q2"])
        self.assertEqual(result["gaps"], [result["gap_items"][0]["text"]])
        self.assertNotIn("未经核实", str(result))
        self.assertEqual(result["answer"], "本期仍可使用。\n\n" + result["gaps"][0])

    def test_holes_in_valid_packet_do_not_hide_siblings(self):
        for key in ("decisions", "coverage"):
            packet = mixed()
            packet["review"][key].pop()
            result = publish(**packet)
            self.assertEqual(released(result), ["C1"])
            self.assertFalse(result["gaps"])
            self.assertEqual(states(result), ["answered", "unverified"])
            self.assertFalse(result["review_complete"])

    def test_unknown_duplicate_ids_wrong_target_or_extra_field_fail_closed(self):
        for patch in ({"decisions": support("C1", "C1")}, {"decisions": support("C1", "C9")},
                      {"decisions": [{"id": "C1", "verdict": "OK"}]},
                      {"coverage": [coverage(2, ["C1"])]},
                      {"coverage": [coverage(1, ["C1"]), coverage(1, ["C1"])]},
                      {"coverage": [coverage(1, ["C1", "C1"])]},
                      {"issues": [issue("missing_source", ["Q1"], ["G1"])]},
                      {"issues": [issue("missing_answer", [], ["C1"])]},
                      {"issues": [issue("missing_answer", ["Q9"], ["C1"])]},
                      {"issues": [None]}, {"decisions": "C1"}, {"candidate_revision": 0}):
            with self.subTest(patch=patch):
                packet = mixed()
                packet["review"].update(patch)
                result = publish(**packet)
                self.assertEqual(result["review_status"], "invalid")
                self.assertEqual(states(result), ["unverified", "unverified"])
                self.assertFalse(result["answer"])
                self.assertFalse(result["claims"] or result["gaps"])

    def test_missing_or_open_question_cannot_be_counted_as_complete(self):
        packet = mixed()
        packet["gaps"].clear()
        review = packet["review"]
        review.update(decisions=support("C1"), issues=[], coverage=[coverage(1, ["C1"]), coverage(2, [], "open")])
        result = publish(**packet)
        self.assertEqual(states(result), ["answered", "open"])
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["review_complete"])
        self.assertIn("missing_answer", {i["code"] for i in result["issues"]})

    def test_condition_must_be_in_the_reviewed_sentence(self):
        packet = mixed()
        candidate = packet["claims"][0]
        verdict = packet["review"]["decisions"][0]
        verdict.update(verdict="CONDITIONAL", condition="若已经预约")
        self.assertFalse(publish(**packet)["claims"])
        candidate["text"] = "若已经预约，本期仍可使用。"
        result = publish(**packet)
        self.assertEqual(result["claims"][0]["text"], candidate["text"])
        self.assertEqual(states(result), ["conditional", "waiting"])

    def test_conflict_needs_two_different_locatable_opposing_excerpts(self):
        packet = mixed()
        verdict = packet["review"]["decisions"][0]
        verdict.update(verdict="CONFLICTING", opposing_refs=["R1"])
        self.assertNotIn("conflict", states(publish(**packet)))
        packet["refs"]["R2"] = {**packet["refs"]["R1"], "id": "E3"}
        verdict["opposing_refs"].append("R2")
        self.assertNotIn("conflict", states(publish(**packet)))
        packet["refs"]["R2"]["quote"] = "取消后立即失效"
        result = publish(**packet)
        self.assertEqual(states(result), ["conflict", "waiting"])
        conflicts = [i for i in result["issues"] if i["code"] == "conflict"]
        self.assertEqual([i["sources"] for i in conflicts], [["R1", "R2"]])
        self.assertFalse(result["claims"])

    def test_issue_alone_cannot_create_a_conflict(self):
        packet = mixed()
        packet["refs"]["R2"] = {"id": "E3", "quote": "本期可以使用"}
        packet["review"]["issues"].append(
            {**issue("conflict", ["Q1"], ["C1"]), "sources": ["R1", "R2"]})
        result = publish(**packet)
        self.assertNotIn("conflict", states(result))
        self.assertFalse(result["claims"])

    def test_unmapped_goal_requires_user_words_and_is_deduplicated(self):
        packet = mixed()
        packet["user_sources"] = {"E1": "本期权益还在吗？收藏保留吗？会继续扣费吗？"}
        missing = issue("unmapped_goal", [], ["E1"], intent="模型额外推断",
                        anchors=[{"id": "E1", "quote": "会继续扣费吗"}])
        packet["review"]["issues"] += [missing, missing]
        result = publish(**packet)
        self.assertEqual(states(result), ["answered", "waiting", "unverified"])
        self.assertEqual(result["questions"][-1]["id"], "Q3")
        self.assertEqual(result["issues"][-1]["targets"], ["Q3"])
        self.assertNotIn("模型额外推断", str(result))
        missing["anchors"][0]["quote"] = "伪造的目标"
        self.assertEqual(publish(**packet)["review_status"], "invalid")

    def test_unknown_reference_or_cyclic_dependency_cannot_be_released(self):
        for patch in ({"depends_on": ["C1"]}, {"depends_on": ["C999"]}, {"refs": ["R999"]}):
            packet = mixed()
            packet["claims"][0].update(patch)
            self.assertEqual(publish(**packet)["review_status"], "invalid")


class FeePublicationTests(unittest.TestCase):
    def test_real_task_dispatch_freezes_fee_targets_and_uses_separate_review(self):
        data = case_input("C2")
        message = data["message"] + "收藏保留吗？"
        questions = [question(1, "这两个月的总额"), question(2, "收藏保留吗")]
        args = {**proposal("C2"), "targets": ["new.1"], "output": "draft",
                "new_questions": [{"intent": q["intent"], "anchors": q["anchors"]} for q in questions]}
        submit = {"targets": ["Q1", "Q2"], "claims": [], "plan_id": "P1",
                  "gaps": [{"targets": ["Q2"], "field": "terms", "need": "收藏保留规则"}]}

        class Reviewer(Model):
            def complete(self, messages, **kwargs):
                if not kwargs["tools"]:
                    packet = json.loads(messages[-1]["content"])
                    refs = {r["quote"]: k for k, r in packet["refs"].items()}
                    audit = billing()["review"]
                    audit["fee_checks"][0]["items"] = [
                        {"line": "C1", "ref": refs["每月9元"], "scope_refs": [refs["无其他费用。"]]}]
                    self.script = iter([reply(audit)])
                return super().complete(messages, **kwargs)

        client = Reviewer(reply(tool="calculate_plan", args=args), reply(submit))
        task = {"task_id": "T1", "number": 1, "user_source_id": "u1", "task_revision": 0,
                "same_subscription": False, "questions": [], "facts": []}
        materials = [{**m, "source_id": str(i), "version": 1} for i, m in enumerate(data["materials"])]
        result = run_turn(client=client, task=task, budget=Budget(), message=message,
                          materials=materials, history=[], mode="normal", scope={}, guard=lambda: None,
                          progress=lambda *args: None, approve=None)
        self.assertEqual(len(client.calls), 3)
        self.assertFalse(client.calls[-1][1]["tools"])
        self.assertEqual(states(result), ["answered", "waiting"])
        self.assertEqual([row["targets"] for row in result["claims"]], [["Q1"], ["Q1"]])
        self.assertEqual(result["claims"][-1]["calculation"]["value"], "18")

    def test_unrelated_omission_keeps_checked_total(self):
        packet = billing()
        packet["review"]["issues"] = [issue("missing_answer", ["Q2"], ["Q2"])]
        packet["review"]["coverage"][1] = coverage(2, [], "open")
        packet["review"]["decisions"].pop()
        packet["gaps"].clear()
        result = publish(**packet)
        self.assertEqual(released(result), ["C1", "C2"])
        self.assertEqual(result["claims"][-1]["calculation"]["value"], "18")
        self.assertEqual(states(result), ["answered", "open"])
        self.assertFalse(result["review_complete"])

    def test_unselected_total_does_not_count_as_a_complete_answer(self):
        packet = billing()
        packet["review"]["coverage"][0]["by"] = ["C1"]
        result = publish(**packet)
        self.assertEqual(released(result), ["C1"])
        self.assertEqual(states(result), ["partial", "waiting"])

    def test_uncited_document_and_a_calculation_id_must_belong_to_this_packet(self):
        packet = billing()
        problem = issue("missing_binding", ["Q1"], ["P1.K2"])
        problem.update(sources=["E4"], next="repair")
        packet["review"]["issues"].append(problem)
        self.assertEqual(publish(**packet)["review_status"], "invalid")
        result = publish(**packet, source_ids={"E1", "E2", "E4"})
        self.assertEqual(released(result), ["C1"])
        self.assertEqual(result["issues"][-1]["affected"], ["C2"])
        problem.update(affected=["P2.K2"])
        self.assertEqual(publish(**packet, source_ids={"E1", "E2", "E4"})["review_status"], "invalid")

    def test_missing_charge_blocks_complete_total_and_leaves_other_prompt(self):
        packet = billing()
        check = packet["review"]["fee_checks"][0]
        check["items"].append({"line": None, "ref": "R4", "scope_refs": []})
        result = publish(**packet)
        self.assertEqual(released(result), ["C1"])
        self.assertEqual(states(result), ["partial", "waiting"])
        self.assertEqual(result["issues"][-1]["code"], "missing_charge")
        self.assertEqual(result["issues"][-1]["sources"], ["R4"])
        self.assertNotIn("已知项目小计", result["answer"])
        self.assertNotIn(packet["claims"][-1]["text"], result["answer"])

    def test_mismatched_scope_unknown_condition_or_missing_checks_block_only_total(self):
        for patch in ({"items": []}, {"items": [{"line": "C1", "ref": "R4", "scope_refs": ["R5"]}]},
                      {"items": [{"line": "C1", "ref": "R3", "scope_refs": ["R2"]}]},
                      {"items": [{"line": "C1", "ref": "R3", "scope_refs": []}]},
                      {"unresolved": ["身份未明"]}, {"excluded": ["没有依据"]}, None):
            with self.subTest(patch=patch):
                packet = billing()
                if patch:
                    packet["review"]["fee_checks"][0].update(patch)
                else:
                    del packet["review"]["fee_checks"]
                result = publish(**packet)
                self.assertEqual(released(result), ["C1"])
                self.assertEqual(states(result), ["partial", "waiting"])
                self.assertFalse(result["review_complete"])

    def test_summaries_depend_on_all_lines_despite_empty_model_dependencies(self):
        for decision in ("INSUFFICIENT", "CONDITIONAL", None):
            packet = billing()
            packet["claims"][-1]["depends_on"] = []
            if decision:
                packet["review"]["decisions"][0]["verdict"] = decision
            else:
                packet["review"]["decisions"].pop(0)
            result = publish(**packet)
            self.assertEqual(released(result), [])
            self.assertEqual(states(result), ["unverified", "waiting"])

    def test_cannot_expand_plan_target_or_represent_fees_as_two_answers(self):
        packet = billing()
        packet["review"]["coverage"][1]["by"].append("C2")
        self.assertFalse(publish(**packet)["claims"])
        packet["claims"][1]["targets"].append("Q2")
        self.assertFalse(publish(**packet)["claims"])

    def test_must_approve_subtotal_separately_and_never_release_both_summaries(self):
        packet = billing()
        subtotal = deepcopy(packet["claims"][-1])
        subtotal["id"] = "C3"
        subtotal["text"] = "已列项目小计18元。"
        subtotal["calculation"]["billing"]["role"] = "subtotal"
        packet["plans"][0]["subtotal"] = "C3"
        packet["claims"].append(subtotal)
        packet["review"]["coverage"][0]["by"].append("C3")
        packet["review"]["decisions"].extend(support("C3"))
        result = publish(**packet)
        self.assertEqual(released(result), ["C1", "C2"])
        self.assertEqual(states(result), ["answered", "waiting"])
        del packet["review"]["fee_checks"]
        self.assertEqual(released(publish(**packet)), ["C1", "C3"])
        packet["review"]["decisions"].pop()
        self.assertEqual(released(publish(**packet)), ["C1"])

    def test_stale_compiler_row_rejected_before_review(self):
        packet = billing()
        plan = {"id": "P1", "turn": 1, "version": 99, "items": packet["claims"]}
        with self.assertRaises(InvalidReview):
            adapt_plan(plan, refs=packet["refs"], targets=["Q1"])

    def test_subtotal_retains_a_repairable_scope_slot_and_never_becomes_a_total(self):
        data = case_input("C2")
        ledger = Ledger(data["message"], data["materials"], [], "normal")
        args = proposal("C2")
        del args["coverage_refs"]
        args, _ = normalize_plan(ledger, args)
        plan = build_plan(ledger, args, "P1")
        packet = billing()
        claims, desc = adapt_plan(plan, targets=["Q1"], refs=packet["refs"])
        self.assertEqual(desc["items"][0]["scope_refs"], [])
        self.assertNotIn("total", desc)
        packet.update(claims=claims, plans=[desc])
        del packet["review"]["fee_checks"]
        result = publish(**packet)
        self.assertEqual(released(result), ["C1", "C2"])
        self.assertEqual(states(result), ["partial", "waiting"])
        self.assertIn("小计", result["answer"])
        self.assertTrue(any(i["code"] == "missing_binding" and i["affected"] == ["P1"]
                            for i in result["issues"]))
        plan["items"][0]["calculation"]["billing"]["price_ref"]["offset"] += 100
        with self.assertRaises(InvalidReview):
            adapt_plan(plan, targets=["Q1"], refs=packet["refs"])
