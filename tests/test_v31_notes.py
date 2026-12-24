"""Versioned summaries and source-scoped questions, without a model or a database."""
import unittest
from tests import test_v3_memory as helpers


class NoteTest(unittest.TestCase):
    def setUp(self):
        f = self.fx = helpers.MemoryTest()
        f.setUp()
        f.submit(f.preview("任务甲", [helpers.terms("前两月12元")]),
                 {"summary": {"text": "摘要甲", "sources": ["E1"]},
                  "open_questions": ["续费甲多少钱？"]})

    def test_missing_suggestion_retires_summary_but_does_not_answer_question(self):
        f = self.fx
        turn = f.submit(f.preview(selected=[1]))
        self.assertEqual(turn["result"]["memory_status"], "stale")
        self.assertEqual(turn["result"]["memory_changes"],
                         {"facts": "unchanged", "summary": "stale", "open_questions": "retained"})
        self.assertEqual(f.task["previous_summary"]["text"], "摘要甲")
        self.assertEqual(f.task["previous_summary"]["turn"], 1)
        current = f.preview(selected=[1, 2])["memory"]
        self.assertNotIn("摘要甲", helpers.dump(current))
        self.assertEqual(current["open_questions"], ["续费甲多少钱？"])
        self.assertEqual(current["question_turns"], [1])
        f.submit(f.preview(selected=[1, 2]), {"facts": [helpers.fact("另一个事实", ["U3"])]})
        self.assertEqual(f.preview(selected=[1])["memory"]["open_questions"], ["续费甲多少钱？"])
        self.assertNotIn("续费甲", helpers.dump(f.preview(selected=[3])))
        f.submit(f.preview(selected=[1]), {"open_questions": []})
        self.assertFalse(f.task["open_questions"])

    def test_only_visible_questions_can_be_closed_and_prior_amount_not_disclosed(self):
        f = self.fx
        f.submit(f.preview("任务乙"), {"open_questions": ["待核乙"]})
        self.assertNotIn("续费甲", helpers.dump(f.preview(selected=[2])))
        self.assertEqual(f.preview(selected=[1])["memory"]["open_questions"], ["续费甲多少钱？"])
        both = f.preview(selected=[1, 2])["memory"]
        self.assertCountEqual(both["open_questions"], ["待核乙", "续费甲多少钱？"])
        f.submit(f.preview(selected=[2]), {"open_questions": []})
        self.assertEqual(f.task["open_questions"], ["续费甲多少钱？"])
        f.submit(f.preview(selected=[1, 2, 3]), {"open_questions": ["补充乙"]})
        self.assertFalse(f.preview(selected=[1, 4])["memory"]["open_questions"])
        self.assertEqual(f.preview(selected=[1, 2, 3, 4])["memory"]["open_questions"], ["补充乙"])

    def test_invalid_or_excerpt_cannot_resolve_previous_question(self):
        f = self.fx
        note = {"summary": {"text": "伪造", "sources": ["Z9"]}, "open_questions": []}
        err = f.submit(f.preview(selected=[1]), note)["result"]
        self.assertEqual(err["memory_status"], "skipped")
        self.assertEqual(err["memory_changes"]["summary"], "stale")
        f.submit(f.preview(selected=[1]), {"open_questions": []},
                 review={"decision": "approve", "scope": "excerpt"})
        self.assertTrue(f.task["open_questions"])
        self.assertNotIn("伪造", helpers.dump(f.task))
        f.edit(action="correct", source_id="E1", old="12", new="18", basis="重新核对")
        self.assertNotIn("摘要甲", helpers.dump(f.task))
        self.assertNotIn("续费甲", helpers.dump(f.preview(selected=[1, 2, 3])))

    def test_legacy_context_read_and_restricted_update(self):
        f = self.fx
        for k in ("question_groups", "summary_turn"):
            f.task.pop(k, None)
        self.assertEqual(f.preview(selected=[1])["memory"]["summary"], "摘要甲")
        f.submit(f.preview(), {"open_questions": []})
        self.assertEqual(f.preview(selected=[1])["memory"]["open_questions"], ["续费甲多少钱？"])
        self.assertNotIn("续费甲", helpers.dump(f.preview(selected=[2])))
        self.assertNotIn("previous_summary", helpers.dump(f.preview(selected=[1, 2])))

    def test_too_many_pending_questions_remain_local_when_not_presented(self):
        f = self.fx
        for n in range(2,16):
            f.submit(f.preview(), {"open_questions": [f"问题{n}"]})
        first = f.preview(selected=range(1,16))
        self.assertEqual(len(first["memory"]["open_questions"]), 12)
        f.submit(first, {"open_questions": []})
        self.assertEqual(len(f.task["open_questions"]), 3)

    def test_question_withdrawal_and_stale_session(self):
        f = self.fx
        before = f.preview(selected=[1])
        f.edit(action="dismiss_questions", turn=1)
        self.assertFalse(f.task["open_questions"])
        with self.assertRaises(ValueError):
            f.submit(before)
        with self.assertRaises(ValueError):
            f.edit(action="dismiss_questions", turn=1)

    def test_edit_does_not_remove_unrelated_pending_items_or_expose_capture_time(self):
        f = self.fx
        f.submit(f.preview("另一个问题"), {"open_questions": ["未涉及合约的独立问题"]})
        self.assertTrue(f.s["turns"][0]["sources"][0]["captured_at"])
        self.assertNotIn("captured_at", helpers.dump(f.preview(selected=[1, 2])))
        f.edit(action="correct", source_id="E1", old="12", new="13", basis="原件录入错误")
        self.assertFalse(f.preview(selected=[1])["memory"]["open_questions"])
        self.assertEqual(f.preview(selected=[2])["memory"]["open_questions"], ["未涉及合约的独立问题"])
        self.assertNotIn("13", helpers.dump(f.preview(selected=[2])["memory"]))
