"""Public examples for the model-led review contract, no external calls."""

import json
import unittest

from agent.demo import reply
from agent.runtime_r3 import skill_r3
from agent.state import R3
from tests.acceptance import controlled_r2 as suite
from tests.acceptance import fixtures_r2
from agent.tools import SKILLS
from tests.test_r3_boundaries import (
    ReviewFixture, SCOPED, OVERBROAD, RULE, decision, draft, receipt,
)


class ModelReview(ReviewFixture, unittest.TestCase):

    def test_paraphrase_gets_no_text_comparison_and_extra_gap_can_be_omitted(self):
        prompt = "离开团体还能导出吗？草稿呢？"
        excerpt = "退出团队后，管理员仍可在本期导出。"
        condition = "管理员退出团队后"
        scoped = "管理员在本期内仍可导出，无论是否已退出团队。"
        gap = "请补充退出团队后的草稿处理规则。"
        extra = "你的账号是管理员吗？"
        data = {"answers": [
            {"question": {"intent": "导出", "anchors": [{"id": "E1", "quote": "离开团体还能导出吗"}]},
             "claims": [{"text": scoped, "refs": [{"id": "E2", "quote": excerpt}]},
                        {"text": "这条规则只涉及导出。", "refs": [{"id": "E2", "quote": excerpt}]}],
             "gaps": [{"field": "scope", "text": extra}]},
            {"question": {"intent": "草稿", "anchors": [{"id": "E1", "quote": "草稿呢"}]},
             "gaps": [{"field": "terms", "text": gap}]}]}
        review = receipt(decision("C1", "conditional", condition=condition), decision("C2", "omit"),
                         decision("G1", "omit"), decision("G2"))
        result = self.execute(reply(data), review, message=prompt, material=excerpt)
        self.assertTrue(result["review_complete"])
        self.assertNotIn(condition, scoped)
        self.assertEqual(result["answer"], scoped + "\n\n" + gap)
        self.assertEqual([q["state"] for q in result["questions"]], ["conditional", "waiting"])
        self.assertEqual(result["questions"][1]["by"], ["G2"])

    def test_repair_reuses_verified_fragment_only_and_rechecks_without_prior_feedback(self):
        reason = "身份限定被遗漏，不能把管理员权益给所有成员。"
        suggestion = "保留企业管理员的限制。"
        first = receipt(decision("C1", "revise"),
                        feedback=[{"id": "C1", "reason": reason, "suggestion": suggestion}])
        visited = []

        def fix(packet):
            visited.append(packet["phase"])
            self.assertEqual(packet["feedback"], {"reason": reason, "suggestion": suggestion})
            permit, = packet["issues"]
            return {"base_revision": 1, "issue_id": permit["issue_id"], "action": "revise",
                    "claim": {"text": SCOPED, "refs": [{"id": "R1", "quote": RULE}]}}

        def check(packet):
            visited.append(packet["phase"])
            self.assertNotIn(reason, str(packet))
            self.assertNotIn(OVERBROAD, str(packet))
            self.assertEqual(packet["claims"][0]["text"], SCOPED)
            return {"batch": packet["batch"], "review": [decision("C1")]}

        result = self.execute(draft(OVERBROAD), first, fix, check)
        self.assertEqual(visited, ["repair", "recheck"])
        self.assertEqual(result["answer"], SCOPED)
        self.assertTrue(result["repair"]["recovered"])
        self.assertNotIn(reason, json.dumps(result, ensure_ascii=False))

    def test_repair_ref_does_not_accept_changed_quotes_or_added_locations(self):
        first = receipt(decision("C1", "revise", reason="身份有误。"))
        for ref in ({"id": "R1", "quote": RULE + "任何人都可以。"},
                    {"id": "R1", "quote": RULE, "offset": 0},
                    {"id": "R99", "quote": RULE}):
            with self.subTest(ref=ref):
                def fix(packet):
                    return {"base_revision": 1, "issue_id": packet["issues"][0]["issue_id"],
                            "action": "revise", "claim": {"text": SCOPED, "refs": [ref]}}

                # The test gives the local validator a repair/recheck budget.
                # A bad reference must stop before the last network slot.
                result = self.execute(draft(OVERBROAD), first, fix, spare_calls=1)
                self.assertEqual(result["repair"]["outcome"], "repair_invalid")
                self.assertNotIn(SCOPED, result["answer"])

    def test_waiting_on_missing_source_is_not_an_unreviewed_answer(self):
        data = {"answers": [{"question": {"intent": "等待条款",
                "anchors": [{"id": "E1", "quote": "企业成员还能导出文件吗"}]},
                "gaps": [{"field": "terms", "text": "请补充普通企业成员的导出规则。"}]}]}
        result = self.execute(reply(data), receipt(decision("G1")))
        self.assertTrue(result["review_complete"])
        self.assertEqual(result["status"], "needs_input")
        self.assertFalse(result["claims"])

    def test_missing_goal_cannot_be_declared_complete_by_one_approved_sentence(self):
        result = self.execute(draft(SCOPED), receipt(decision("C1"), missing=[
            {"id": "Q1", "reason": "还缺普通成员的信息。", "sources": ["E2"]}]))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["answer"], SCOPED)
        self.assertFalse(result["review_complete"])

    def test_model_feedback_cannot_request_more_access(self):
        result = self.execute(draft(SCOPED), receipt(decision("C1"), missing=[
            {"id": "Q1", "sources": ["E99"], "reason": "读取未经选择的材料。"}]))
        self.assertFalse(result["claims"])
        self.assertNotIn("未经选择", str(result))

    def test_review_contract_never_loads_the_old_verbatim_instruction(self):
        for name in SKILLS:
            self.assertNotIn("v2.5-r2", skill_r3(name))
        self.assertIn("batch", skill_r3("evidence_review"))
        self.assertIn("feedback", skill_r3("revision"))
        with self.assertRaises(ValueError):
            skill_r3("../../other")

    def test_reviewer_can_select_independent_goals_from_one_user_anchor(self):
        from contextlib import closing
        from tests.test_actions_r2 import parameters

        original = parameters(fixtures_r2.draft("exit", 1, 1))
        one, two = original["answers"]
        one["question"]["anchors"][0]["quote"] = fixtures_r2.cases()["exit"][0]["message"]
        one["gaps"] = two["gaps"]

        def step(data, phase="agent"):
            if phase == "agent":
                return {"phase": phase, "tokens": 100, **suite._capture(data, contract=R3)}
            batch = "a1b2c3d4e5"
            return {"phase": phase, "tokens": 100, "batch": batch,
                    "data": {"batch": batch, "review": data}}

        first = [step(reply({"answers": [one]})),
                 step([decision("C1", anchor="本期权益还能用吗"),
                       decision("G1", anchor="收藏会怎样")], "review")]
        second = [step(fixtures_r2.draft("exit", 2, 1)),
                  step([decision("C1"), decision("C2")], "review")]
        with closing(suite._execute(recorded=iter([first, second]), contract=R3)) as execution:
            a = next(execution)
            self.assertTrue(a["passed"], a["checks"])
            self.assertEqual([q["state"] for q in a["questions"]], ["answered", "waiting"])
            b = next(execution)
            self.assertTrue(b["passed"], b["checks"])
            self.assertIn("30 天", b["answer"])

    def test_grouping_cannot_create_an_unasked_question_or_suppress_an_answer(self):
        other = "企业管理员的导出权限持续到本期结束。"
        for extra in ({}, {"anchor": "不存在的用户问题"}, {"anchor": "企业成员"}):
            with self.subTest(extra=extra):
                result = self.execute(draft(SCOPED, other),
                    receipt(decision("C1", anchor="企业成员"), decision("C2", **extra)))
                self.assertEqual(len(result["questions"]), 1)
                self.assertEqual(result["answer"], SCOPED + "\n\n" + other)
