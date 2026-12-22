"""Offline only. Scripted judgments test their execution, not model accuracy."""
import unittest

from agent.demo import reply
from tests.test_r3_boundaries import ReviewFixture, decision, receipt


ASK = "会员到期后已预约的课还能上吗？"
FOLLOW_UP = "能改期吗？"
RULE = "会员到期后，已预约的课程仍可参加。"
NOTE = "这段条款未说明已预约的课程能否改期。"
PROMPT = "请补充会员到期后的课程改期规则。"


def claim(text):
    return {"text": text, "refs": [{"id": "E2", "quote": RULE}]}


def question(quote):
    return {"intent": quote, "anchors": [{"id": "E1", "quote": quote}]}


class ReviewNotes(ReviewFixture, unittest.TestCase):
    def test_cited_note_does_not_reopen_answered_question(self):
        draft = {"question": question(ASK), "claims": [claim(RULE), claim(NOTE)]}
        result = self.execute(reply({"answers": [draft]}), receipt(decision("C1"), decision("C2")),
                              message=ASK, material=RULE)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["gaps"], [])
        self.assertIn(NOTE, result["answer"])
        self.assertEqual(result["claims"][1]["evidence"][0]["quote"], RULE)

    def test_explicit_follow_up_waits_for_evidence(self):
        draft = [{"question": question(ASK), "claims": [claim(RULE)]},
                 {"question": question(FOLLOW_UP), "gaps": [{"field": "terms", "text": PROMPT}]}]
        result = self.execute(reply({"answers": draft}), receipt(decision("C1"), decision("G1")),
                              message=ASK + FOLLOW_UP, material=RULE)
        self.assertEqual(result["status"], "partial")
        self.assertEqual([q["state"] for q in result["questions"]], ["answered", "waiting"])
        self.assertEqual(result["gaps"], [PROMPT])

    def test_omitted_prompt_preserves_independent_answer(self):
        draft = {"question": question(ASK), "claims": [claim(RULE)],
                 "gaps": [{"field": "terms", "text": PROMPT}]}
        result = self.execute(reply({"answers": [draft]}), receipt(decision("C1"), decision("G1", "omit")),
                              message=ASK, material=RULE)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["answer"], RULE)
        self.assertEqual(result["questions"][0]["by"], ["C1"])
