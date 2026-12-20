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


if __name__ == "__main__":
    unittest.main()
