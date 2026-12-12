"""No paid calls: build continuations from locally generated fake receipts."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.acceptance.cases import select_cases
from tests.acceptance.checks import review_decisions
from tests.acceptance.runner import EVALUATION_SCOPE, FixedClient, images_for, load_prefix, prepare_continuation, run_batch, validate_plan
from model_profiles import read_profile


class SequenceClient(FixedClient):
    def __init__(self, responses):
        self.responses = iter(responses)
        self.count = 0

    def create(self, **options):
        self.count += 1
        self.response = deepcopy(next(self.responses))
        # New providers return current schema fields; live legacy extraction
        # must still match the old fields retained in continuation caches.
        self.response["plan"].update(duration_intent="none", stage="pre_subscription", reply_language="en")
        self.last_usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        self.last_response_meta = {"finish_reason": "stop", "content_state": "text"}
        return super().create(**options)


class ContinuationTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="continuation-unit-")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.profile = read_profile({"base_url": "http://127.0.0.1:1/never", "model": "fake", "auth": "key",
                                     "protocol": "chat", "images": True, "reasoning": "low", "max_tokens": 12000}, "acceptance")
        self.cases = select_cases(identifiers="06A")
        old_cases = deepcopy(self.cases)
        old_cases[0]["steps"][1]["review"].pop("confirm_fields")
        client = SequenceClient(s["mock"] for s in old_cases[0]["steps"])
        with redirect_stdout(io.StringIO()):
            self.original = run_batch(old_cases, images_for(old_cases), self.profile, self.root / "source",
                                      mode="live", key="synthetic-key", inner=client)
        self.assertEqual(client.count, 2)
        self.assertEqual(self.original["cases"][0]["status"], "needs_manual_review")
        self.source = self.root / "source/report.json"
        self.source_bytes = self.source.read_bytes()

    def prepare(self):
        with redirect_stdout(io.StringIO()), patch("tests.acceptance.runner.connect", side_effect=AssertionError("no provider in preparation")):
            return prepare_continuation(self.source, "06A", self.root / "plan")

    def execute(self, plan, client, **changes):
        with redirect_stdout(io.StringIO()):
            return run_batch(self.cases, images_for(self.cases), self.profile, self.root / "continued",
                             mode="live", key="synthetic-key", limits=plan["limits"], inner=client,
                             continuation=changes.get("continuation", plan["continuation"]))

    def test_preparation_and_continuation_only_call_the_missing_turn(self):
        plan = self.prepare()
        validate_plan(plan, plan["approval"])
        self.assertEqual(plan["planned_replay_turns"], 2)
        self.assertEqual(plan["planned_api_calls"], 1)
        self.assertEqual(plan["limits"]["max_calls"], 1)
        self.assertEqual(plan["evaluation_scope"], EVALUATION_SCOPE)
        self.assertEqual(plan["analysis_mode"], "legacy")
        preflight = json.loads((self.root / "plan/preflight/report.json").read_text(encoding="utf-8"))
        self.assertEqual(preflight["calls"], [])
        self.assertFalse(preflight["passed"])  # A ready preview is not a completed acceptance case.
        self.assertEqual(preflight["cases"][0]["status"], "ready_for_live")
        text = json.dumps(plan["continuation"]["next_preview"]["summary"], ensure_ascii=False)
        self.assertIn("30.00 元", text)
        self.assertNotIn("25.00 元", text)
        client = SequenceClient([self.cases[0]["steps"][2]["mock"]])
        report = self.execute(plan, client)
        self.assertTrue(report["passed"])
        self.assertEqual(client.count, 1)
        self.assertEqual(len(report["calls"]), 1)
        self.assertEqual(report["calls"][0]["turn"], 3)
        self.assertEqual(len(report["replayed_turns"]), 2)
        turns = report["cases"][0]["turns"]
        self.assertEqual(turns[2]["first_answer"]["estimate"]["amount"], "61.00 元")
        self.assertEqual([t["origin"] for t in turns], ["recorded_response", "recorded_response", "live"])
        saved = json.loads((self.root / "continued/report.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["usage"]["external_call_attempts"], 1)
        self.assertEqual(saved["usage"]["reported_tokens"]["total_tokens"], 2)
        self.assertEqual(self.source.read_bytes(), self.source_bytes)

    def test_extra_cycle_confirmation_is_narrow_and_does_not_choose_a_conflict(self):
        step = self.cases[0]["steps"][1]
        price = {"id": "price", "turn": 2, "source_id": "T1", "quote": "续费价格为每月30元"}
        cycle = {**price, "id": "cycle"}
        context = {"turn": 2, "findings": [("renewal_price", 3000, price), ("cycle", "按月", cycle)]}
        answer = {"reviews": [{"evidence_id": "price", "replace": True}, {"evidence_id": "cycle", "replace": False}]}
        decisions, refused = review_decisions(self.cases[0], step, answer, context)
        self.assertFalse(refused)
        self.assertEqual([d["action"] for d in decisions], ["replace", "confirm"])
        answer["reviews"][1]["replace"] = True
        decisions, refused = review_decisions(self.cases[0], step, answer, context)
        self.assertTrue(refused)
        self.assertEqual(len(decisions), 1)
        answer["reviews"][1]["replace"] = False
        context["findings"][1] = ("cycle", "按年", cycle)
        decisions, refused = review_decisions(self.cases[0], step, answer, context)
        self.assertTrue(refused)
        self.assertEqual(len(decisions), 1)

    def test_source_change_invalidates_plan_before_a_paid_request(self):
        plan = self.prepare()
        self.source.write_bytes(self.source_bytes + b"\n")
        with self.assertRaises(ValueError):
            validate_plan(plan, plan["approval"])

    def test_cached_prompt_change_cannot_silently_fall_back_to_live(self):
        plan = self.prepare()
        altered = deepcopy(plan["continuation"])
        altered["prefix"][0]["preview_digest"] = "wrong"
        client = SequenceClient([])
        report = self.execute(plan, client, continuation=altered)
        self.assertFalse(report["passed"])
        self.assertEqual(client.count, 0)
        self.assertEqual(report["calls"], [])

    def test_changed_next_preview_stops_after_free_replay(self):
        plan = self.prepare()
        altered = deepcopy(plan["continuation"])
        altered["next_preview"]["content_digest"] = "wrong"
        client = SequenceClient([])
        report = self.execute(plan, client, continuation=altered)
        self.assertFalse(report["passed"])
        self.assertEqual(client.count, 0)
        self.assertEqual(len(report["replayed_turns"]), 2)
        self.assertEqual(report["calls"], [])

    def test_altered_cached_response_fails_offline_preparation(self):
        source = json.loads(self.source_bytes)
        source["cases"][0]["turns"][1]["extraction"]["findings"][0]["value"] = "9000"
        self.source.write_text(json.dumps(source), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse((self.root / "plan/plan.json").exists())
        prepared = json.loads((self.root / "plan/preflight/report.json").read_text(encoding="utf-8"))
        self.assertEqual(prepared["calls"], [])

    def test_free_fixtures_or_nonconsecutive_receipts_cannot_be_live_history(self):
        source = json.loads(self.source_bytes)
        source["mode"] = "offline"
        self.source.write_text(json.dumps(source), encoding="utf-8")
        with self.assertRaises(ValueError):
            load_prefix(self.source, self.cases[0])
        source["mode"] = "live"
        source["cases"][0]["turns"][1]["number"] = 3
        self.source.write_text(json.dumps(source), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "轮次不连续"):
            load_prefix(self.source, self.cases[0])

    def test_old_legacy_report_can_be_replayed_but_model_reports_cannot(self):
        source = json.loads(self.source_bytes)
        source["evaluation_scope"] = "evidence_extraction_and_state"
        source.pop("analysis_mode")
        self.source.write_text(json.dumps(source), encoding="utf-8")
        self.assertEqual(len(load_prefix(self.source, self.cases[0])["prefix"]), 2)
        source["analysis_mode"] = "model"
        self.source.write_text(json.dumps(source), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "不是旧提取"):
            load_prefix(self.source, self.cases[0])
        source["analysis_mode"] = "legacy"
        source["evaluation_scope"] = "model_calculation"
        self.source.write_text(json.dumps(source), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "不是旧提取"):
            load_prefix(self.source, self.cases[0])


if __name__ == "__main__":
    unittest.main()
