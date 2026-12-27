import unittest

from agent.budget import Budget, BudgetExceeded


PROMPT = [{"role": "user", "content": "material-must-not-be-logged"}]


class BudgetTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.budget = Budget(clock=lambda: self.now)

    def spend(self, stage="agent", tokens=1000):
        limits = self.budget.before(stage, PROMPT, [])
        self.budget.record({"usage": {"total_tokens": tokens, "completion_tokens_details": {"reasoning_tokens": 50}}})
        return limits

    def test_six_slots_include_candidate_and_independent_review(self):
        for _ in range(4):
            self.assertTrue(self.budget.can_investigate(PROMPT))
            self.assertEqual(self.spend(), {"max_tokens": 16000, "timeout": 85})
        self.assertFalse(self.budget.can_investigate(PROMPT))
        with self.assertRaises(BudgetExceeded):
            self.spend()
        self.spend("draft")
        with self.assertRaises(BudgetExceeded):
            self.spend("draft")
        self.spend("review")
        with self.assertRaises(BudgetExceeded):
            self.spend("review")
        report = self.budget.report()
        self.assertEqual((report["calls"], report["total_tokens"]), (6, 6000))
        self.assertNotIn(PROMPT[0]["content"], str(report))
        self.assertEqual(report["stages"][-1]["stage"], "review")

    def test_dynamic_time_reservation(self):
        self.now = 120
        self.assertEqual(self.spend()["timeout"], 5)
        self.now = 127
        self.assertFalse(self.budget.can_investigate(PROMPT))
        self.assertEqual(self.spend("draft")["timeout"], 28)
        self.now = 228
        self.assertEqual(self.spend("review")["timeout"], 12)
        self.now = 240
        with self.assertRaises(BudgetExceeded):
            self.spend("review")

    def test_dynamic_token_reservation_and_final_overshoot(self):
        self.spend(tokens=82_000)
        self.assertFalse(self.budget.can_investigate(PROMPT))
        self.assertLess(self.spend("draft", 12_000)["max_tokens"], 16_000)
        self.spend("review", 27_000)
        self.assertEqual(self.budget.total_tokens, 121_000)
        with self.assertRaises(BudgetExceeded):
            self.spend("review")

    def test_unknown_usage_stops_all_stages(self):
        for invalid in ({}, {"usage": None}, {"usage": {"total_tokens": True}},
                        {"usage": {"total_tokens": -1}}, {"usage": {"total_tokens": "10"}}):
            budget = Budget()
            budget.before("agent", PROMPT, [])
            budget.record(invalid)
            self.assertTrue(budget.report()["usage_missing"])
            self.assertFalse(budget.can_investigate(PROMPT))
            with self.assertRaises(BudgetExceeded):
                budget.before("review", PROMPT, [])

    def test_pending_and_duplicate_accounting_cannot_take_new_slots(self):
        self.budget.before("agent", PROMPT, [])
        with self.assertRaises(BudgetExceeded):
            self.spend()
        self.budget.record({"usage": {"total_tokens": 100}})
        with self.assertRaises(BudgetExceeded):
            self.budget.record({"usage": {"total_tokens": 100}})
        self.assertEqual((self.budget.calls, self.budget.total_tokens), (1, 100))

    def test_long_evidence_can_end_research_before_slot_limit(self):
        self.assertFalse(self.budget.can_investigate([{"role": "user", "content": "文" * 28_000}]))
        self.assertTrue(self.budget.can_investigate([{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 100_000}}]}]))
        with self.assertRaises(BudgetExceeded):
            self.budget.before("review", PROMPT, [{"type": "function"}])

    def test_last_observation_can_be_used_without_another_investigation(self):
        for _ in range(4):
            self.spend()
        self.assertFalse(self.budget.can_investigate(PROMPT))
        self.assertTrue(self.budget.can_finish(PROMPT))
        self.assertEqual(self.budget.calls, 4)
        self.spend("draft")
        self.assertFalse(self.budget.can_finish(PROMPT))
        self.spend("review")

    def test_investigation_deadline_reserves_draft_and_review(self):
        self.assertEqual(self.budget.investigation_remaining(), 125)
        self.now = 125
        self.assertEqual(self.budget.investigation_remaining(), 0)
        self.assertTrue(self.budget.can_finish(PROMPT))
        self.now = 155
        self.assertFalse(self.budget.can_finish(PROMPT))
        self.assertEqual(self.spend("review")["timeout"], 85)

    def test_unsettled_or_missing_usage_cannot_be_bypassed(self):
        self.spend(tokens=500)
        self.budget.before("agent", PROMPT, [])
        for phase in ("pending", "returned_without_total"):
            with self.subTest(phase=phase):
                if phase == "returned_without_total":
                    self.budget.record({"usage": {"prompt_tokens": 300, "completion_tokens": 50}})
                self.assertFalse(self.budget.can_finish(PROMPT))
                self.assertFalse(self.budget.can_investigate(PROMPT))
                self.assertTrue(self.budget.report()["usage_missing"])
                self.assertEqual(self.budget.report()["total_tokens"], 500)
                self.assertEqual(self.budget.report()["stages"][-1]["total_tokens"], None)
                with self.assertRaises(BudgetExceeded):
                    self.spend("review")

    def test_larger_evidence_can_consume_the_draft_reserve(self):
        self.spend(tokens=86_000)
        self.assertTrue(self.budget.can_finish(PROMPT))
        self.assertFalse(self.budget.can_finish([{"role": "user", "content": "文" * 6200}]))

    def test_long_first_investigation_shares_only_writer_room(self):
        budget = Budget(clock=lambda: self.now, estimate=lambda *_: 30_000)
        limits = budget.before("agent", PROMPT, [], review_messages=PROMPT)
        self.assertEqual(limits["max_tokens"], 7000)
        budget.record({"usage": {"total_tokens": 37_000}})
        self.assertFalse(budget.can_investigate(PROMPT, review_messages=PROMPT))
        self.assertEqual(budget.before("draft", PROMPT, [], review_messages=PROMPT)["max_tokens"], 7000)
        budget.record({"usage": {"total_tokens": 37_000}})
        self.assertEqual(budget.before("review", PROMPT, [])["max_tokens"], 16_000)
        oversized = Budget(clock=lambda: self.now, estimate=lambda *_: 35_000)
        self.assertFalse(oversized.can_investigate(PROMPT, review_messages=PROMPT))


if __name__ == "__main__":
    unittest.main()
