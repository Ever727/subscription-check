"""Test approval and report behavior with temporary paths and offline clients."""

from contextlib import ExitStack, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent import demo
from . import runner


def sample():
    return {"status": "complete", "checks": {"fixture": True}, "answer": "<script> example@example.org",
            "state": {"hidden": "internal-protocol-data"}, "claims": [], "actions": ["read_webpage"],
            "usage": {"calls": 4, "total_tokens": 400, "usage_missing": False}}


class AcceptanceTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.output = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(runner, "OUTPUT", self.output))
        stack.enter_context(redirect_stdout(io.StringIO()))
        self.credentials = stack.enter_context(patch.object(runner, "_credential"))
        self.provider = stack.enter_context(patch.object(runner, "DeepSeek", return_value=demo.DemoClient()))

    def plan(self):
        self.assertEqual(runner.main(["plan"]), 0)
        self.credentials.assert_not_called()
        self.provider.assert_not_called()
        path = next(self.output.glob("plan-*/plan.json"))
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["controlled_pages"]["A"], demo.pages("A"))
        self.assertEqual(data["controlled_pages"]["B"], demo.pages("B"))
        return path, ["live", "--approve", runner._digest(data)]

    def test_approval_bound_to_both_page_versions(self):
        path, args = self.plan()
        with patch.object(demo, "pages", return_value={}):
            self.assertEqual(runner.main(args), 2)
        path.write_text("{}", encoding="utf-8")
        self.assertEqual(runner.main(args), 2)
        self.credentials.assert_not_called()
        self.provider.assert_not_called()

    def test_approval_single_use_and_report_excludes_state(self):
        path, args = self.plan()
        with patch.object(demo, "run_case", return_value=sample()) as run:
            self.assertEqual(runner.main(args), 0)
            self.assertEqual(runner.main(args), 2)
        self.credentials.assert_called_once()
        self.assertEqual(run.call_count, 2)
        for suffix in ("html", "json"):
            report = path.with_name("report." + suffix).read_text(encoding="utf-8")
            self.assertNotIn("internal-protocol-data", report)
            self.assertNotIn("example@example.org", report)
            if suffix == "html":
                self.assertIn("&lt;script&gt;", report)

    def test_missing_usage_or_unsuccessful_checks_stop_before_second_case(self):
        for update in ({"checks": {}}, {"checks": {"test": False}},
                       {"usage": {"calls": 1, "total_tokens": 0, "usage_missing": True}}):
            with patch.object(demo, "run_case", return_value={**sample(), **update}) as run:
                self.assertEqual(runner.main(["offline"]), 1)
                run.assert_called_once()
        self.credentials.assert_not_called()
        self.provider.assert_not_called()

    def test_full_offline_duo(self):
        self.assertEqual(runner.main(["offline"]), 0)
        self.credentials.assert_not_called()
        self.provider.assert_not_called()
        path = next(self.output.glob("*/report.json"))
        report = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual([case["case"] for case in report["cases"]], ["A", "B"])
        self.assertEqual(report["mode"], "offline")
        self.assertTrue(all(row["passed"] for row in report["cases"]))
        self.assertLessEqual(report["calls"], 12)

    def test_single_b_uses_only_approved_inputs_and_limits(self):
        self.assertEqual(runner.main(["plan", "--case", "B"]), 0)
        path, = self.output.glob("plan-*/plan.json")
        plan = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(plan["cases"], ["B"])
        self.assertEqual(list(plan["controlled_pages"]), ["B"])
        self.assertEqual(list(plan["routes"]), ["B"])
        self.assertNotIn(demo.HK, path.read_text("utf-8"))
        self.assertEqual(plan["limits_per_batch"], {"calls": 6, "stop_at_reported_tokens": 120000})
        self.assertIn("model_profiles.py", plan["versions"])
        args = ["live", "--approve", runner._digest(plan)]
        with patch.object(demo, "run_case", wraps=demo.run_case) as calls:
            self.assertEqual(runner.main(args), 0)
            self.assertEqual(runner.main(args), 2)
            calls.assert_called_once()
            self.assertEqual(calls.call_args.args[1], "B")
        report = json.loads(path.with_name("report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["planned_cases"], ["B"])
        self.assertEqual(report["completion"], [1, 1])
        self.assertEqual(report["not_run"], [])
        trace = path.with_name("trace.jsonl")
        self.assertEqual(runner.main(["replay", str(trace)]), 0)
        self.assertEqual(runner.main(["rescore", str(trace)]), 0)
        score, = self.output.glob("rescore-*/rescore.json")
        item, = json.loads(score.read_text("utf-8"))["cases"]
        self.assertTrue(item["requires_manual_review"])
        self.assertEqual(item["changed_checks"], [])
        self.credentials.assert_called_once()
        self.provider.assert_called_once()

    def test_single_case_cannot_expand_or_override_its_budget(self):
        for cases in ([], ["B", "A"], ["B", "B"], "A", ["unknown"]):
            with self.assertRaises(runner.TraceError):
                runner._plan("fixture", cases)
        for key, value in (("cases", ["A", "B"]), ("limits_per_batch", {"calls": 12}),
                           ("recipient", "https://example.org/"), ("model", "other")):
            data = {**runner._plan("fixture", ["B"]), key: value}
            digest = runner._digest(data)
            folder = self.output / ("plan-" + digest)
            folder.mkdir()
            (folder / "plan.json").write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(runner.main(["live", "--approve", digest]), 2)
            self.assertFalse((folder / "used").exists())
        self.assertEqual(runner.main(["offline", "--case", "B", "--inject-first-error"]), 2)
        self.credentials.assert_not_called()
        self.provider.assert_not_called()

    def test_rescore_only_changes_grade_and_keeps_historical_stop(self):
        old_score = demo.score
        def false_negative(result, variant):
            return {**old_score(result, variant), "playlist": False}
        with patch.object(demo, "score", false_negative):
            self.assertEqual(runner.main(["offline"]), 1)
        trace, = self.output.glob("*/trace.jsonl")
        originals = {p: p.read_bytes() for p in trace.parent.iterdir()}
        self.assertEqual(runner.main(["replay", str(trace)]), 1)
        self.assertEqual(runner.main(["rescore", str(trace)]), 0)
        self.assertTrue(all(p.read_bytes() == data for p, data in originals.items()))
        path, = self.output.glob("rescore-*/rescore.json")
        summary = json.loads(path.read_text("utf-8"))
        self.assertEqual(summary["not_run"], ["B"])
        self.assertEqual(summary["new_model_calls"], 0)
        row, = summary["cases"]
        self.assertEqual(row["classification"], "possible_grader_false_negative")
        self.assertEqual(row["changed_checks"], ["playlist"])
        self.assertTrue(row["requires_manual_review"])
        self.assertFalse(row["original_passed"])
        self.assertTrue(row["rescored_passed"])
        self.credentials.assert_not_called()
        self.provider.assert_not_called()

    def test_rescore_rejects_changed_evidence_answer_or_old_pass_flag(self):
        self.assertEqual(runner.main(["offline", "--case", "A"]), 0)
        trace, = self.output.glob("*/trace.jsonl")
        original = trace.read_text("utf-8")
        for field in ("answer", "claims"):
            rows = [json.loads(line) for line in original.splitlines()]
            rows[-1]["data"][field] = "altered"
            trace.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
            self.assertEqual(runner.main(["rescore", str(trace)]), 1)
        trace.write_text(original, encoding="utf-8")
        report = trace.with_name("report.json")
        data = json.loads(report.read_text("utf-8"))
        data["cases"][0]["passed"] = False
        report.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(runner.main(["rescore", str(trace)]), 2)
        self.credentials.assert_not_called()
        self.provider.assert_not_called()


if __name__ == "__main__":
    unittest.main()
