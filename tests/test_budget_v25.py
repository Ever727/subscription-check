"""D1. Exercise the same budget with a fake clock and no model or network traffic."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from agent.budget import Budget, BudgetExceeded, MAX_TOKENS
from agent.permissions import Access, Denied
from storage.service import Service
from tests.acceptance.scenarios import BillingBudget


PROMPT = [{"role": "user", "content": "synthetic request"}]
PACKET = [{"role": "user", "content": "synthetic frozen evidence"}]
TOOLS = [{"type": "function"}]


class BudgetPaths(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.budget = Budget(clock=lambda: self.now)

    def spend(self, stage, tokens=1000):
        limits = self.budget.before(stage, PROMPT, [], review_messages=PACKET)
        self.budget.record({"usage": {"total_tokens": tokens}})
        return limits

    def test_two_remaining_slots_allow_local_repair_without_a_new_investigation(self):
        for stage in ("agent", "agent", "draft", "review"):
            self.spend(stage)
        before = self.budget.report()
        for _ in range(2):
            self.assertEqual(self.budget.assess("agent")["reason"], "call_limit")
            self.assertTrue(self.budget.assess("draft")["allowed"])
            path = self.budget.assess("repair", PROMPT, review_messages=PACKET)
            self.assertTrue(path["allowed"])
            self.assertEqual((path["stage"], path["max_tokens"], path["timeout"]), ("repair", 16000, 85))
        self.assertEqual(before, self.budget.report())
        self.spend("repair")
        self.spend("recheck")
        self.assertEqual(self.budget.calls, 6)
        self.assertEqual([item["stage"] for item in self.budget.report()["stages"]],
                         ["agent", "agent", "draft", "review", "repair", "recheck"])
        for stage in ("review", "repair", "recheck"):
            with self.assertRaises(BudgetExceeded):
                self.spend(stage)
        self.assertNotIn("synthetic", str(self.budget.report()))

    def test_one_slot_is_only_enough_for_an_existing_review(self):
        for _ in range(4):
            self.spend("agent")
        self.spend("review")
        for stage in ("agent", "approval", "draft", "repair"):
            self.assertEqual(self.budget.assess(stage, PROMPT, review_messages=PACKET)["reason"],
                             "call_limit")
        self.assertEqual(self.spend("review")["max_tokens"], 16000)

    def test_repair_and_recheck_never_open_tools_or_another_repair(self):
        self.assertEqual(self.budget.assess("repair", PROMPT, review_messages=PACKET)["reason"], "stage_order")
        self.spend("review")
        self.assertEqual(self.budget.assess("repair", PROMPT)["reason"], "review_required")
        self.assertEqual(self.budget.assess("recheck", PACKET)["reason"], "stage_order")
        with self.assertRaises(BudgetExceeded):
            self.budget.before("repair", PROMPT, TOOLS, review_messages=PACKET)
        self.spend("repair")
        with self.assertRaises(BudgetExceeded):
            self.budget.before("recheck", PACKET, TOOLS)
        for stage in ("agent", "draft", "review", "approval", "repair"):
            self.assertEqual(self.budget.assess(stage, PROMPT, review_messages=PACKET)["reason"], "stage_order")
        self.spend("recheck")
        for stage in ("agent", "approval", "review", "repair", "recheck"):
            self.assertFalse(self.budget.assess(stage, PROMPT, review_messages=PACKET)["allowed"])
        self.assertEqual(self.budget.calls, 3)

    def test_approval_time_draft_and_repair_use_the_same_deadline(self):
        self.spend("review")
        self.now = 124
        self.assertEqual(self.budget.assess("approval")["timeout"], 1)
        with self.assertRaises(ValueError):
            self.budget.before("approval", [], [])
        self.now = 125
        self.assertEqual(self.budget.investigation_remaining(), 0)
        self.assertEqual(self.budget.assess("draft", PROMPT)["timeout"], 30)
        self.now = 154
        self.assertEqual(self.spend("repair")["timeout"], 1)
        self.now = 239
        self.assertEqual(self.budget.assess("recheck", PACKET)["timeout"], 1)
        self.now = 240
        self.assertEqual(self.budget.assess("recheck", PACKET)["reason"], "deadline")
        with self.assertRaises(BudgetExceeded):
            self.spend("recheck")
        self.assertEqual(self.budget.calls, 2)

    def test_packet_size_limits_repair_and_rebuilt_packet_is_checked_again(self):
        self.spend("review", 82_000)
        large = [{"role": "user", "content": "原文" * 8000}]
        self.assertTrue(self.budget.assess("repair", PROMPT, review_messages=PACKET)["allowed"])
        for stage in ("draft", "repair"):
            self.assertEqual(self.budget.assess(stage, PROMPT, review_messages=large)["reason"],
                             "insufficient_tokens")
        with self.assertRaises(BudgetExceeded):
            self.budget.before("repair", PROMPT, [], review_messages=large)
        self.assertLess(self.spend("repair", 15000)["max_tokens"], 16000)
        self.assertTrue(self.budget.assess("recheck", PACKET)["allowed"])
        self.assertEqual(self.budget.assess("recheck", large)["reason"], "insufficient_tokens")
        self.assertEqual(self.budget.calls, 2)

    def test_usage_missing_or_exhausted_never_allows_recheck_or_external_actions(self):
        for raw, reason in ((None, "usage_missing"), ({}, "usage_missing"),
                            ({"usage": {"total_tokens": MAX_TOKENS - 1000}}, "token_limit")):
            with self.subTest(raw=raw):
                self.budget = Budget()
                self.spend("review")
                self.budget.before("repair", PROMPT, [], review_messages=PACKET)
                if raw is not None:
                    self.budget.record(raw)
                for stage in ("recheck", "review", "approval", "draft", "agent", "repair"):
                    self.assertEqual(self.budget.assess(stage, PROMPT)["reason"], reason)
                self.assertEqual(self.budget.calls, 2)
                self.assertEqual(self.budget.report()["usage_missing"], reason == "usage_missing")

    def test_legacy_batch_stop_is_respected_by_probes_and_requests(self):
        self.budget = BillingBudget(MAX_TOKENS - 1000, 4)
        self.spend("review")
        for stage in ("approval", "repair", "review"):
            self.assertEqual(self.budget.assess(stage, PROMPT, review_messages=PACKET)["reason"], "batch_limit")
        with self.assertRaises(BudgetExceeded):
            self.spend("repair")
        self.assertEqual(self.budget.calls, 1)

    def test_transport_receives_the_original_deadline_and_cannot_follow_missing_usage(self):
        self.now = 60
        transport = Mock(controlled=True)
        transport.search_public_web.return_value = []
        approve = Mock(return_value=True)
        access = Access({"web": True, "service": "Sample"}, lambda: None, approve, self.budget, transport)
        access.search(["service"])
        self.assertEqual(transport.search_public_web.call_args.kwargs["deadline"], 125)
        self.budget.before("agent", PROMPT, [])
        self.budget.record({})
        with self.assertRaises(Denied):
            access.search(["service"], extra_topic="退款")
        approve.assert_not_called()
        transport.search_public_web.assert_called_once()
        self.assertEqual(access.counts["http"], 0)

    def test_approval_in_service_shares_job_start_time_and_model_usage(self):
        # Run the exact job synchronously so fake queue delay and approval are deterministic.
        control = Mock(job={"started_at": 0})
        control.approve.return_value = True
        control.commit.return_value = "committed"

        def run(*, budget, approve, **kwargs):
            self.assertEqual(budget.remaining(), 180)
            self.assertTrue(approve({"kind": "query"}))
            control.approve.assert_called_once_with({"kind": "query"}, 65)
            budget.before("agent", PROMPT, [])
            budget.record({})
            self.assertIsNone(approve({"kind": "query"}))
            control.approve.assert_called_once()
            return {}

        with TemporaryDirectory() as directory:
            service = Service(Path(directory), key="synthetic", clock=lambda: self.now,
                              runner=run, client_factory=lambda *_: object())
            self.now = 60
            service.jobs.submit = lambda work, owner: work(control)
            session = service.new()
            preview = service.preview({"id": session["id"], "revision": session["revision"],
                                       "message": "sample", "scope": {"web": True}})
            payload = {k: preview[k] for k in ("id", "revision", "preview_id")}
            self.assertEqual(service.start({**payload, "consent": True}), "committed")
