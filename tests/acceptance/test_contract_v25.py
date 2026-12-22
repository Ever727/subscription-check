"""Synthetic service contract, branch isolation and versioned playback checks."""
from contextlib import ExitStack, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from agent.demo import reply
from agent.diagnostics import trace_version
from . import baseline_v24, runner
from .scenarios import ScriptedTransport, TraceError
from .trace import replay


class TaskContractTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(redirect_stdout(StringIO()))
        stack.enter_context(patch.object(runner, "OUTPUT", self.root))
        for entry in ("tests.acceptance.runner._credential", "providers.deepseek.DeepSeek.request",
                      "web_tools._request"):
            stack.enter_context(patch(entry, side_effect=AssertionError("offline only")))

    def test_characterization_distinguishes_baseline_defects_from_controls(self):
        snapshot = baseline_v24.characterize()
        self.assertEqual(snapshot["external_calls"], 0)
        rows = {item["case"]: item for item in snapshot["observations"]}
        self.assertEqual(len(rows), 9)
        self.assertEqual(set(snapshot["differences"]),
                         {"unrelated", "authorized_duration", "contract_image",
                          "equivalent", "other_plan", "repair_after_four"})
        self.assertEqual(rows["unrelated"]["published"], "line")
        self.assertEqual(rows["mandatory"]["published"], "line")
        self.assertEqual(rows["authorized_duration"]["actual"], "duration_missing")
        self.assertEqual(rows["contract_image"]["rejection"], "superseded_input")
        self.assertEqual(rows["other_plan"]["proposed"], "total")
        self.assertEqual(rows["other_plan"]["published"], "line")
        repair = rows["repair_after_four"]
        self.assertEqual(repair["values"], ["48", "135", "183"])
        self.assertEqual(repair["calls"], 4)
        self.assertTrue(repair["can_draft"])
        self.assertFalse(repair["can_investigate"])

    def test_adapter_can_be_blocked_without_calling_a_provider(self):
        wire = ScriptedTransport(reply({"claims": []}))
        entered, release = wire.hold(1)
        response = []
        client = wire.client_factory()
        worker = Thread(target=lambda: response.append(client.complete(
            [{"role": "user", "content": "公开测试"}], tools=[], max_tokens=100, timeout=10)))
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(len(wire.sent), 1)
            self.assertFalse(response)
        finally:
            release.set()
            worker.join(2)
        self.assertEqual(response, [reply({"claims": []})])

    def record(self):
        self.assertEqual(runner.main(["offline-v25"]), 0)
        trace, = self.root.glob("offline-v25-*/trace.jsonl")
        return trace

    def test_two_independent_branch_runs_and_exact_replay(self):
        path = self.record()
        raw = path.read_text("utf-8")
        for field in ("preview_id", "reasoning_content", "task_id", "source_id", "question_id", "messages", "synthetic"):
            self.assertNotIn(field, raw)
        rows = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual([(r["case"], r["turn"], r["history"]) for r in rows], [
            ("supplement", 1, []), ("supplement", 2, [1]), ("switch", 1, []), ("switch", 2, [])])
        self.assertEqual([r["task_revision"] for r in rows], [1, 2, 1, 1])
        self.assertEqual([r["revision"] for r in rows], [1, 2, 1, 2])
        self.assertEqual([[q["state"] for q in r["questions"]] for r in rows],
                         [["answered", "waiting"], ["answered", "answered"],
                          ["answered", "waiting"], ["answered"]])
        self.assertEqual(sum(r["calls"] for r in rows), 8)
        before = {p: p.read_bytes() for p in path.parent.iterdir()}
        comparison = replay(path, self.root)
        self.assertEqual(comparison["source_contract"], "v2.5")
        self.assertEqual(comparison["external_calls"], 0)
        self.assertTrue(all(row["matched"] and row["passed"] for row in comparison["cases"]))
        self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_stale_scripts_mixed_versions_and_tampered_rows_are_rejected(self):
        path = self.record()
        self.assertEqual(trace_version("v2.4"), 1)
        self.assertEqual(trace_version("v2.5"), 2)
        self.assertIsNone(trace_version("future"))
        file = path.with_name("plan.json")
        source = file.read_text("utf-8")
        for change in ({"trace_version": 1}, {"trace_version": True},
                       {"contract_version": "future"}, {"contract_version": "v2.4"},
                       {"web": True}, {"branches": {}}):
            file.write_text(json.dumps({**json.loads(source), **change}), encoding="utf-8")
            with self.assertRaises(TraceError):
                replay(path, self.root)
        file.write_text(source, encoding="utf-8")
        with self.assertRaises(TraceError):
            replay(path, self.root, rescore=True)
        rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
        for change in ({"contract_version": "v2.4"}, {"schema_version": 1},
                       {"turn": 7}, {"answer": "tampered"}, {"questions": []}):
            altered = [{**rows[0], **change}, *rows[1:]]
            path.write_text("\n".join(map(json.dumps, altered)), encoding="utf-8")
            with self.assertRaises(TraceError):
                replay(path, self.root)
