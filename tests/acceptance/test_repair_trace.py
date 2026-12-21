"""Offline amendment recording, replay and G scoring-version controls."""
from contextlib import ExitStack, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent.demo import reply
from . import evidence_cases, runner, scenarios
from .trace import G_CONTENT, G_PRESENTATION, Playback, Recorder, TraceError, replay


class RepairTraceTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(runner, "OUTPUT", self.root))
        stack.enter_context(redirect_stdout(io.StringIO()))
        for name in ("tests.acceptance.runner._credential", "providers.deepseek.DeepSeek.complete",
                     "web_tools._request"):
            stack.enter_context(patch(name, side_effect=AssertionError("offline only")))

    def record(self, payload, *, marked=True, phase="draft", **marker):
        rec = Recorder("G", "local")
        rec.bind(**scenarios.case_input("G"), approve=None, transport=scenarios.NoWeb())
        if marked:
            rec.event(dict(stage="direct_draft", purpose="document_repair", targets=["r1.C3", "r1.C4"],
                           step=0, elapsed_ms=30, **marker))
        usage = {"elapsed_seconds": 0.2, "stages": [{"stage": phase, "total_tokens": 100}]}
        rec.response(phase, [], reply(payload), usage)
        return rec

    def test_only_valid_local_draft_can_record_and_replay_repair_items(self):
        gap = {"target": "r1.C3", "gap": "date"}
        claim = {"text": evidence_cases.CAPACITY, "refs": [{"id": "E2", "quote": evidence_cases.CAPACITY}]}
        edit = {"target": "r1.C4", "claim": claim}
        body = {"repairs": [edit, gap]}
        recorded = self.record(body)
        model = Playback(recorded.rows)
        replayed = model.complete([], tools=[], max_tokens=100, timeout=1, json_mode=True)
        self.assertEqual(model.sizes, [])
        self.assertEqual(json.loads(replayed["choices"][0]["message"]["content"]), body)
        for value in (dict(body, extra="private"), {"repairs": [gap, gap]},
                      {"repairs": [edit, dict(gap, claim=claim)]},
                      {"repairs": [edit, dict(gap, target="r2.C3")]},
                      {"repairs": [edit, dict(gap, gap="terms")]},
                      {"repairs": [gap, dict(edit, claim=dict(claim, calculation="K1"))]},
                      {"repairs": [gap, dict(edit, claim=dict(claim, refs=[dict(claim["refs"][0], extra="private")]))]}):
            with self.subTest(value=value):
                invalid = self.record(value).rows
                self.assertIsNone(invalid[-1]["data"]["data"])
                self.assertFalse(invalid[-1]["data"]["valid_shape"])
                tampered = deepcopy(recorded.rows)
                tampered[-1]["data"]["data"] = value
                with self.assertRaises(TraceError):
                    Playback(tampered)
        for phase in ("agent", "draft", "review"):
            action = self.record(body, marked=False, phase=phase).rows[-1]["data"]
            self.assertFalse(action["valid_shape"])
            self.assertIsNone(action["data"])
        with self.assertRaises(TraceError):
            Playback(recorded.rows[2:])  # a repair detached from its requested targets

    def test_omission_must_be_bound_to_the_same_recorded_target(self):
        body = {"repairs": [{"target": "r1.C3", "omit": "date"},
                            {"target": "r1.C4", "gap": "agreement_version"}]}
        recorded = self.record(body, omittable=["r1.C3"])
        self.assertTrue(recorded.rows[-1]["data"]["valid_shape"])
        Playback(recorded.rows)
        for bad in ([], ["r1.C4"], "r1.C3", ["r1.C3", "r1.C5"]):
            with self.subTest(bad=bad):
                self.assertIsNone(self.record(body, omittable=bad).rows[-1]["data"]["data"])
                changed = deepcopy(recorded.rows)
                changed[-2]["data"]["omittable"] = bad
                with self.assertRaises(TraceError):
                    Playback(changed)

    def test_stopped_and_unreported_repair_costs_are_distinct(self):
        rec = self.record({})
        rec.rows.pop()  # model request interrupted before returning a response
        rec.event(dict(stage="model_error", phase="draft", elapsed_ms=530))
        cost = rec.repair_cost({"stages": [{"stage": "draft", "total_tokens": None}]})
        self.assertEqual(cost, dict(calls=1, targets=2, elapsed_ms=500, usage_missing=True, total_tokens=0))
        rec.rows.pop()
        rec.event(dict(stage="stop", code="budget_exhausted", elapsed_ms=31))
        self.assertEqual(rec.repair_cost({"stages": []}),
                         dict(calls=0, targets=0, elapsed_ms=0, usage_missing=False, total_tokens=0))

    def test_local_repair_is_reported_separately_from_tool_errors_and_reviews(self):
        first = evidence_cases.script("G")[0]["choices"][0]["message"]["tool_calls"][0]
        draft = json.loads(first["function"]["arguments"])
        full = draft["claims"][1]
        draft["claims"][1] = {"text": "两份条款都写明，" + evidence_cases.CAPACITY,
                              "refs": [{"id": "E2", "quote": evidence_cases.CAPACITY}]}
        fixes = {"repairs": [{"target": "r1.C2", "claim": full}]}
        with patch.object(evidence_cases, "script", return_value=[reply(draft), reply(fixes)]):
            self.assertEqual(runner.main(["offline", "--case", "G"]), 0)
        folder, = self.root.iterdir()
        case, = json.loads((folder / "report.json").read_text("utf-8"))["cases"]
        self.assertEqual(set(case["content_checks"]), set(G_CONTENT))
        self.assertEqual(set(case["presentation_checks"]), set(G_PRESENTATION))
        self.assertEqual(case["interface_errors"], [])
        self.assertTrue(case["review_complete"])
        self.assertEqual([s["stage"] for s in case["usage"]["stages"]], ["agent", "review", "draft", "review"])
        cost = case["document_repair"]
        self.assertEqual((cost["calls"], cost["targets"], cost["total_tokens"]), (1, 1, 100))
        self.assertFalse(cost["usage_missing"])
        html = (folder / "report.html").read_text("utf-8")
        for title in ("内容检查", "独立审查", "重复检查", "草稿局部修订", "工具接口"):
            self.assertIn(title, html)
        self.assertNotIn("repairs", html)
        matched, = replay(folder / "trace.jsonl", self.root)["cases"]
        self.assertTrue(matched["matched"])
        self.assertEqual(matched["comparison"], "matched")

    def test_grade_extension_is_not_a_grader_error_or_a_new_run(self):
        score = evidence_cases.score
        def legacy(result, case):
            return {k: v for k, v in score(result, case).items() if k not in G_PRESENTATION}
        def upgraded(result, case):
            return dict(legacy(result, case), no_duplicate_claims=True, no_duplicate_questions=False)

        with patch.object(evidence_cases, "score", legacy):
            self.assertEqual(runner.main(["offline", "--case", "G"]), 0)
        folder, = self.root.iterdir()
        saved = {file: file.read_bytes() for file in folder.iterdir()}
        trace = folder / "trace.jsonl"
        with patch.object(evidence_cases, "score", upgraded):
            strict, = replay(trace, self.root)["cases"]
            self.assertFalse(strict["matched"])
            self.assertEqual(strict["comparison"], "grading_only")
            result, = replay(trace, self.root, rescore=True)["cases"]
            self.assertEqual(result["classification"], "check_set_changed")
            self.assertEqual(result["added_checks"], sorted(G_PRESENTATION))
            self.assertEqual(result["changed_checks"], [])
            self.assertTrue(result["original_passed"] and result["requires_manual_review"])
            self.assertFalse(result["rescored_passed"])
            self.assertNotIn("no_duplicate_questions", result["original_checks"])
            self.assertFalse(result["checks"]["no_duplicate_questions"])
            self.assertTrue(all(path.read_bytes() == content for path, content in saved.items()))

            # Even a last-event difference is ineligible if the answer changed.
            rows = [json.loads(line) for line in trace.read_text("utf-8").splitlines()]
            rows[-1]["data"]["answer"] += "changed"
            trace.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
            changed, = replay(trace, self.root, rescore=True)["cases"]
            self.assertEqual(changed["comparison"], "workflow_changed")
            self.assertEqual(changed["classification"], "workflow_changed")
            self.assertFalse(changed["rescored_passed"])
