"""Run the public benchmark with isolated fixtures and no network or local profile access."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from model_api import ModelError
from model_profiles import Connection, Profile
from test_agent import client_with, finding, turn
from test_model_calculation_flow import response
from tools import evaluate_public as public


CASE = ("A1", "adobe", "请按两个月算。", "不下发评分标准-SENTINEL")
TERMS = "每月20元。" * 25
BASELINE = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "普通回答"}]},
                       {"type": "reasoning", "text": "provider-only"}]}


def intake():
    return turn(observations=[finding("pricing_terms", "每月20元", "每月20元", "F1")],
                duration_intent="explicit", months=2, duration_quote="请按两个月算", focus="cost", allow_web=False)


def plan():
    return {"id": "C1", "label": "两个月支出", "purpose": "费用", "unit": "CNY", "expression": "price * months",
            "inputs": [{"name": "price", "value": "20", "unit": "CNY", "source_id": "R1", "quote": "每月20元"},
                       {"name": "months", "value": "2", "unit": "month", "source_id": "user", "quote": "请按两个月算"}],
            "assumptions": []}


def fake(*responses, tokens=5):
    client = client_with(*responses)
    client.last_usage = {"total_tokens": tokens}
    return client


class PublicEvaluationTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        public.write(self.directory / "adobe.json", {
            "url": "https://example.invalid/terms", "captured_at": "2026-12-13", "text": TERMS})
        self.connection = Connection(Profile("test", "模拟", "https://example.invalid", "fake"), "private-credential")
        self.profiles = self.mock(public, "ProfileStore").return_value
        self.profiles.read.return_value = ({"test": self.connection.profile}, "")
        self.profiles.resolve.return_value = self.connection
        self.connect = self.mock(public, "connect")
        self.mock(public, "CASES", [CASE])
        self.mock(public, "print")

    def mock(self, target, name, *args):
        p = patch.object(target, name, *args, create=True)
        self.addCleanup(p.stop)
        return p.start()

    def read(self, name):
        return json.loads((self.directory / name).read_text(encoding="utf-8"))

    def test_full_model_reply_and_baseline_share_frozen_input_without_grading_criteria(self):
        frozen = public.freeze(self.directory, "test")
        self.connect.assert_not_called()
        self.assertEqual(frozen["limits"]["max_calls"], 5)
        (self.directory / "adobe.json").write_text("source removed after freeze")
        self.connect.side_effect = [
            fake(intake(), response(calculations=[plan()]), response([{"text": "两个月共40元。", "citations": ["C1", "R1"]}])),
            fake(BASELINE)]
        report = public.run(self.directory)
        agent = report["cases"][0]["agent"]
        baseline = report["cases"][0]["baseline"]
        self.assertEqual(agent["status"], "complete", agent)
        self.assertEqual(agent["answer"]["analysis_mode"], "model")
        self.assertEqual(agent["visible_answer"], "两个月共40元。")
        self.assertEqual(agent["answer"]["calculations"][0]["result"], "40.00")
        self.assertEqual(agent["answer"]["reply"]["sources"]["C1"]["method"], "计算工具")
        self.assertEqual((agent["call_count"], agent["reported_tokens"]), (3, 15))
        self.assertGreaterEqual(agent["seconds"], 0)
        self.assertEqual((baseline["call_count"], baseline["visible_answer"]), (1, "普通回答"))
        calls = report["calls"]
        self.assertEqual(calls[0]["request"]["input"], calls[-1]["request"]["input"])
        self.assertIn(TERMS, json.dumps(calls[0]["request"]["input"], ensure_ascii=False))
        self.assertNotIn("SENTINEL", json.dumps(calls))
        self.assertNotIn("provider-only", json.dumps(report))
        self.assertNotIn("private-credential", json.dumps([frozen, report]))
        self.assertEqual(self.read("summary.json")["agent"]["ungraded"], 1)
        self.assertIsNone(self.read("summary.json")["agent"]["pass_rate"])
        with self.assertRaises(FileExistsError):
            public.run(self.directory)
        with self.assertRaises(ValueError):
            public.freeze(self.directory, "test")
        self.assertEqual(self.connect.call_count, 2)

    def test_correcting_a_failed_calculation_fits_four_call_budget(self):
        public.freeze(self.directory, "test")
        wrong = plan()
        wrong["inputs"][0]["value"] = "999"
        self.connect.side_effect = [
            fake(intake(), response(calculations=[wrong]), response(calculations=[plan()]),
                 response([{"text": "两个月共40元。", "citations": ["C1", "R1"]}])),
            fake(BASELINE)]
        case = public.run(self.directory)["cases"][0]
        self.assertEqual(case["agent"]["status"], "complete")
        self.assertEqual(case["agent"]["call_count"], 4)
        self.assertEqual(case["agent"]["visible_answer"], "两个月共40元。")
        self.assertEqual(case["baseline"]["call_count"], 1)

    def test_failed_and_unavailable_replies_are_not_retried_or_removed_from_denominator(self):
        self.mock(public, "CASES", [CASE, ("A2", *CASE[1:])])
        public.freeze(self.directory, "test")
        self.connect.side_effect = [
            fake(intake(), ModelError("private-credential")), fake(ModelError("private-credential")),
            fake(intake(), response([{"text": "每月20元。", "citations": ["R1"]}])), fake(BASELINE)]
        report = public.run(self.directory)
        failed = report["cases"][0]
        self.assertNotIn("private-credential", json.dumps(report))
        self.assertEqual(failed["agent"]["status"], "unavailable")
        self.assertEqual(failed["baseline"]["status"], "error")
        self.assertEqual((failed["agent"]["call_count"], failed["baseline"]["call_count"]), (2, 1))
        review = self.read("review.json")
        review["cases"]["A1"]["agent"] = "pass"
        public.write(self.directory / "review.json", review)
        with self.assertRaises(ValueError):
            public.summarize(self.directory)
        review["cases"]["A1"]["agent"] = ""
        review["cases"]["A2"].update(agent="pass", baseline="fail")
        public.write(self.directory / "review.json", review)
        summary = public.summarize(self.directory)
        self.assertEqual(summary["denominator"], 2)
        self.assertEqual(summary["agent"]["not_answered"], 1)
        self.assertEqual(summary["agent"]["pass_rate"], 0.5)
        self.assertEqual(summary["baseline"]["pass_rate"], 0)
        self.assertEqual(summary["baseline"]["failed"], 1)
        self.assertEqual(self.connect.call_count, 4)
        report["cases"][0]["agent"]["status"] = "complete"
        public.write(self.directory / "report.json", report)
        with self.assertRaises(ValueError):
            public.summarize(self.directory)

    def test_old_plan_or_lower_budget_rejected_even_with_recomputed_digest(self):
        original = public.freeze(self.directory, "test")
        for mutation in ({"version": 1}, {"limits": {**original["limits"], "max_calls": 2}}, {"analysis_mode": "legacy"}):
            altered = {**original, **mutation}
            altered.pop("digest")
            altered["digest"] = public.digest(altered)
            public.write(self.directory / "plan.json", altered)
            with self.assertRaises(ValueError):
                public.run(self.directory)
        self.assertFalse((self.directory / "started.json").exists())
        self.profiles.resolve.assert_not_called()
        self.connect.assert_not_called()

    def test_strict_per_case_and_group_limits_leave_room_for_baseline(self):
        report = {"limits": public.limits(2), "calls": []}
        self.assertEqual(public.limits(10)["max_calls"], 50)
        agent, baseline = fake(*[BASELINE] * 5), fake(BASELINE, BASELINE)
        self.connect.side_effect = [agent, baseline]
        for mode, maximum in (("agent", 4), ("baseline", 1)):
            client = public.Metered(self.connection, "A1", mode, report, Mock())
            for _ in range(maximum):
                client.create()
            with self.assertRaises(public.BudgetExceeded):
                client.create()
        self.assertEqual((agent.create.call_count, baseline.create.call_count), (4, 1))
        self.assertEqual(len(report["calls"]), 5)

    def test_token_threshold_stops_both_groups_and_retains_rows(self):
        frozen = public.freeze(self.directory, "test")
        agent = fake(intake())
        agent.last_usage = {"prompt_tokens": frozen["limits"]["max_total_tokens"] - 1, "completion_tokens": 1}
        self.connect.side_effect = [agent, fake(BASELINE)]
        report = public.run(self.directory)
        self.assertEqual(len(report["calls"]), 1)
        for mode in public.MODES:
            self.assertEqual(report["cases"][0][mode]["status"], "budget_exhausted")
            self.assertEqual(self.read("summary.json")[mode]["not_answered"], 1)


if __name__ == "__main__":
    unittest.main()
