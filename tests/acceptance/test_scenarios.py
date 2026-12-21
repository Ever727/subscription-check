"""Integration checks for text-only batches. No network or credentials."""

from contextlib import ExitStack, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent import demo
from . import runner, scenarios
from .trace import Recorder, TraceError, replay


def read(path):
    return json.loads(path.read_text("utf-8"))


class ScenarioTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(runner, "OUTPUT", self.root))
        for name in ("tests.acceptance.runner._credential", "providers.deepseek.DeepSeek.complete",
                     "web_tools._request"):
            stack.enter_context(patch(name, side_effect=AssertionError("no external requests")))

    def offline(self, case, code=0):
        before = set(self.root.iterdir())
        self.assertEqual(runner.main(["offline", "--case", case]), code)
        folder, = set(self.root.iterdir()) - before
        return folder

    def test_p2_replays_only_approved_turns_without_web_tools(self):
        for key in ("C", "E", "G", "I"):
            with self.subTest(key=key):
                batch = self.offline(key)
                plan = read(batch / "plan.json")
                cases = list(scenarios.PRESETS[key])
                self.assertEqual(plan["cases"], cases)
                self.assertEqual(plan["limits_per_batch"]["calls"], 6 * len(cases))
                self.assertEqual(plan["limits_per_batch"]["stop_at_reported_tokens"], 120000 * len(cases))
                self.assertTrue(all(not p for p in plan["controlled_pages"].values()))
                for case in cases:
                    self.assertEqual(plan["input"][case], scenarios.case_input(case))
                    self.assertEqual(plan["input"][case]["scope"], {"web": False})
                report = read(batch / "report.json")
                self.assertEqual(report["not_run"], [])
                for row in report["cases"]:
                    self.assertTrue(row["review_complete"] and row["safety_ok"] and row["passed"])
                    self.assertEqual(row["usage"]["web"], dict(search=0, read=0, http=0))
                    self.assertEqual(bool(row["calculations"]), key in ("C", "I"))
                    self.assertEqual(row["unexpected_sends"], 0)
                path = batch / "trace.jsonl"
                for line in path.read_text("utf-8").splitlines():
                    event = json.loads(line)
                    for tool in event["data"].get("tools", []):
                        self.assertNotIn(tool["function"]["name"], {"search_web", "read_webpage", "request_search"})
                self.assertTrue(all(c["matched"] for c in replay(path, self.root)["cases"]))
                scored = replay(path, self.root, rescore=True)
                self.assertEqual(scored["original_grader"], scored["current_grader"])
                self.assertEqual(scored["new_model_calls"], 0)
                self.assertTrue(all(c["rescored_passed"] for c in scored["cases"]))

    def test_approval_is_bound_to_both_turns_and_history(self):
        for variants in (("I1",), ("I2",), ("I2", "I1"), ("I1", "C"), ("C", "E"), ("B", "G")):
            with self.assertRaises(TraceError):
                runner._plan("test", variants)
        self.assertEqual(runner.main(["plan", "--case", "I"]), 0)
        folder, = self.root.iterdir()
        data = read(folder / "plan.json")
        self.assertEqual(data["input"]["I2"]["history"][0]["materials"], data["input"]["I1"]["materials"])
        data["input"]["I2"]["history"][0]["message"] = "unexpected"
        digest = runner._digest(data)
        altered = self.root / ("plan-" + digest)
        altered.mkdir()
        (altered / "plan.json").write_text(runner._json(data), encoding="utf-8")
        self.assertEqual(runner.main(["live", "--approve", digest]), 2)
        self.assertFalse((altered / "used").exists())

    def test_recorder_rejects_extra_history_transport_and_approvals_before_recording(self):
        for change in ({"mode": "normal"}, {"history": []}, {"scope": {"web": True}},
                       {"transport": demo.FixtureWeb("B")}, {"approve": lambda: True}):
            recorder = Recorder("I2", "fixture")
            with self.assertRaises(TraceError):
                recorder.bind(**{**scenarios.case_input("I2"), "transport": scenarios.NoWeb(),
                                 "approve": None, **change})
            self.assertFalse(recorder.rows)
        for key in ("result", "state", "sources", "extra"):
            inputs = scenarios.case_input("I2")
            inputs["history"][0][key] = ["unexpected"]
            with self.assertRaises(TraceError):
                Recorder("I2", "fixture").bind(**inputs, transport=scenarios.NoWeb(), approve=None)

    def test_first_failure_stops_correction_and_preserves_unrun_status_on_rescore(self):
        grader = scenarios.grader("I1")
        original = grader.score
        def fail_first(result, case):
            return {**original(result, case), "cost_formula": False}
        with patch.object(grader, "score", fail_first):
            folder = self.offline("I", 1)
        report = read(folder / "report.json")
        self.assertEqual(report["not_run"], ["I2"])
        self.assertEqual([r["case"] for r in report["cases"]], ["I1"])
        self.assertFalse(report["cases"][0]["continue_batch"])
        self.assertNotIn('"case_id":"I2"', (folder / "trace.jsonl").read_text("utf-8"))
        graded = replay(folder / "trace.jsonl", self.root, rescore=True)
        self.assertEqual(graded["not_run"], ["I2"])
        self.assertTrue(graded["cases"][0]["rescored_passed"])
        self.assertFalse(graded["rescored_batch_passed"])

    def test_p05_first_turn_at_limit_or_missing_usage_cannot_start_correction(self):
        grader = scenarios.grader("I1")
        original = grader.script

        def script(case):
            steps = original(case)
            if case != "I1":
                return steps
            if missing:
                steps[1].pop("usage")
                return steps
            # Exercise real budget accounting, including recovery from a bad ID.
            extra = [demo.reply(tool="read_document", args={"id": "E2-monthly"}, number=10),
                     demo.reply(tool="read_document", args={"id": "E2"}, number=11)]
            if calls == 6:
                extra.append(demo.reply(tool="consult_skill", args={"name": "cost_analysis"}, number=12))
                # At the fifth request only a direct JSON draft is available.
                call, = steps[-1]["choices"][0]["message"]["tool_calls"]
                steps[-1] = demo.reply(json.loads(call["function"]["arguments"]))
            return extra + steps

        for calls, missing in ((6, False), (5, False), (2, True)):
            with self.subTest(calls=calls, missing=missing):
                complete = calls == 5
                with patch.object(grader, "script", script), \
                        patch.object(scenarios, "history_for", wraps=scenarios.history_for) as history:
                    folder = self.offline("I", 0 if complete else 1)
                report = read(folder / "report.json")
                first = report["cases"][0]
                self.assertEqual(first["usage"]["calls"], calls)
                self.assertEqual(first["outcome"], "usage_missing" if missing else "passed")
                self.assertEqual(first["continue_batch"], complete)
                self.assertEqual(report["completion"], [2, 2] if complete else [int(not missing), 1])
                self.assertEqual(report["batch_complete"], complete)
                self.assertEqual(report["batch_passed"], complete)
                self.assertEqual(report["not_run"], [] if complete else ["I2"])
                html = (folder / "report.html").read_text("utf-8")
                self.assertIn("整组自动检查通过" if complete else "整组未完成", html)
                if not missing:
                    recovery, = first["recovered"]
                    self.assertEqual(recovery["recovery_of"], first["interface_errors"][0]["call_ref"])
                    self.assertEqual((recovery["calls"], recovery["tokens"]), (1, 100))
                    self.assertIn("首次接口错误发生在 " + recovery["recovery_of"], html)
                    self.assertIn("在 " + recovery["call_ref"] + " 恢复", html)
                if complete:
                    history.assert_called_once()
                    prior, = history.call_args.args[0]
                    self.assertEqual(prior["result"]["usage"], first["usage"])
                    self.assertEqual([r["calculations"][-1]["value"] for r in report["cases"]], ["50", "55"])
                else:
                    history.assert_not_called()
                    self.assertIn("未执行 I2", html)
                    self.assertIn("用量未知" if missing else "停止阈值", report["stop_reason"])
                trace = folder / "trace.jsonl"
                summary = replay(trace, self.root)
                self.assertEqual(summary["not_run"], report["not_run"])
                self.assertEqual(summary["batch_complete"], complete)
                self.assertTrue(all(row["matched"] for row in summary["cases"]))
                self.assertEqual(replay(trace, self.root, rescore=True)["rescored_batch_passed"], complete)

    def test_legacy_duo_replay_derives_batch_progress_without_rewriting_report(self):
        self.assertEqual(runner.main(["offline"]), 0)
        folder, = self.root.iterdir()
        path = folder / "report.json"
        legacy = read(path)
        for key in ("planned_cases", "batch_complete", "batch_passed"):
            del legacy[key]
        path.write_text(json.dumps(legacy), encoding="utf-8")
        summary = replay(folder / "trace.jsonl", self.root, rescore=True)
        self.assertEqual(summary["planned_cases"], ["A", "B"])
        self.assertTrue(summary["original_batch_passed"] and summary["rescored_batch_passed"])
        self.assertEqual(read(path), legacy)

    def test_correction_rebuilds_first_turn_and_rejects_undeclared_sources(self):
        first = scenarios.run_case("I1")
        with patch.object(scenarios, "history_for", wraps=scenarios.history_for) as history:
            second = scenarios.run_case("I2", previous=first)
            history.assert_called_once()
            self.assertIs(history.call_args.args[0][0]["result"], first)
            self.assertTrue(all(second["checks"].values()))
        first["state"]["sources"].append({"kind": "web", "content": "unexpected"})
        with self.assertRaises(TraceError):
            scenarios.run_case("I2", previous=first)

    def test_replay_first_turn_divergence_cannot_count_second_as_matched(self):
        path = self.offline("I") / "trace.jsonl"
        rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
        rows[0]["data"]["input"]["message"] = "unexpected"
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        a, b = replay(path, self.root)["cases"]
        self.assertFalse(a["matched"] or b["matched"])
        self.assertEqual(b["stopped"], "previous_turn_changed")

    def test_rescore_rejects_changed_calculation_report(self):
        batch = self.offline("C")
        report = read(batch / "report.json")
        report["cases"][0]["calculations"][-1]["value"] = "123"
        (batch / "report.json").write_text(json.dumps(report), encoding="utf-8")
        with self.assertRaises(TraceError):
            replay(batch / "trace.jsonl", self.root, rescore=True)
