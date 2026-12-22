"""No provider or credential access, including the single-use live CLI checks."""
from contextlib import ExitStack, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent.demo import reply
from agent.state import R2
from providers import deepseek
from . import controlled_r2 as controlled, runner
from .trace import replay, TraceError


class R2Acceptance(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(redirect_stdout(StringIO()))
        stack.enter_context(patch.object(runner, "OUTPUT", self.root))
        self.credential = stack.enter_context(patch.object(runner, "_credential", side_effect=AssertionError))
        self.provider = stack.enter_context(patch.object(deepseek.DeepSeek, "request", side_effect=AssertionError))
        stack.enter_context(patch("web_tools._request", side_effect=AssertionError))

    def plan(self):
        self.assertEqual(0, runner.main(["plan-v25-r2"]))
        self.credential.assert_not_called()
        self.provider.assert_not_called()
        path, = self.root.glob("r2-plan-*/plan.json")
        data = json.loads(path.read_text("utf-8"))
        self.assertEqual(data["contract_version"], R2)
        self.assertEqual(data["trace_version"], 3)
        self.assertEqual(data["recipient"], "https://api.deepseek.com/chat/completions")
        self.assertFalse(data["web"])
        self.assertEqual(data["limits_per_batch"], {"calls": 24, "stop_at_reported_tokens": 120000})
        self.assertEqual(data["limits_per_turn"], {"calls": 6, "seconds": 240})
        self.assertEqual(data["limits_per_request"], {"output_tokens": 16000, "seconds": 85})
        self.assertEqual(4, sum(map(len, data["input"].values())))
        self.assertIn("tests/acceptance/fixtures_r2.py", data["versions"])
        self.assertIn("storage/service.py", data["versions"])
        return path, data, ["live-v25-r2", "--approve", controlled._digest(data)]

    def test_invalid_approval_or_changed_implementation_never_requests_a_key(self):
        path, data, args = self.plan()
        self.assertEqual(runner.main(["live-v25-r2", "--approve", "../other"]), 2)
        with patch.object(controlled, "_versions", return_value={}):
            self.assertEqual(runner.main(args), 2)
        for changed in ({"recipient": "https://example.org"}, {"nonce": None}, {"web": True},
                        {"model": "unknown"}, {"input": {}}, {"trace_version": 2}):
            controlled._write(path, {**data, **changed})
            self.assertEqual(2, runner.main(args))
        self.credential.assert_not_called()
        self.provider.assert_not_called()
        self.assertFalse((path.parent / "used").exists())

    def test_approval_consumed_before_credential_and_never_retried(self):
        path, _, args = self.plan()
        self.credential.side_effect = EOFError
        self.assertEqual(runner.main(args), 2)
        self.assertTrue((path.parent / "used").exists())
        self.assertEqual(runner.main(args), 2)
        self.credential.assert_called_once()
        self.provider.assert_not_called()

    def test_shared_stop_line_precedes_every_send(self):
        spec = controlled.fixtures_r2.cases()["exit"][0]
        packet = {"request": spec["message"], "turn": 1, "scope": {"web": False},
                  "documents": [{"kind": "user", "turn": 1, "text": spec["message"]},
                                {"kind": "text", "turn": 1, "text": spec["material"]}]}
        body = {"messages": [{"role": "system"}, {"role": "user", "content": json.dumps(packet)}],
                "model": controlled.MODEL, "reasoning_effort": "low", "max_tokens": 600}
        for tokens, outcome in ((120000, "batch_limit"), (None, "usage_missing"), (0, "usage_missing")):
            self.provider.reset_mock()
            self.provider.side_effect = None
            response = reply({"answers": []})
            response["usage"]["total_tokens"] = tokens
            self.provider.return_value = response
            batch = controlled._Batch(self.provider)
            batch.start("exit", 1)
            batch(controlled.URL, body, timeout=20)
            self.assertEqual(batch.stop, outcome)
            batch.start("cost", 1)
            with self.assertRaises(ValueError):
                batch(controlled.URL, body, timeout=20)
            self.provider.assert_called_once()
        self.provider.reset_mock()
        batch = controlled._Batch(self.provider)
        batch.start("cost", 1)
        with self.assertRaisesRegex(ValueError, "unexpected_documents"):
            batch(controlled.URL, body, timeout=20)
        self.provider.assert_not_called()

    def test_private_or_native_fields_are_not_projected(self):
        response = reply({"answers": []})
        response["choices"][0]["message"]["reasoning_content"] = "hidden"
        self.assertEqual({"data": {"answers": []}}, controlled._capture(response))
        for result in (reply({"answers": ["sk-private-secret"]}), reply({"no": "unknown"}),
                       reply(tool="submit_answer", args={"message": "private@example.org"})):
            with self.assertRaises(ValueError):
                controlled._capture(result)

    def test_replay_restores_actions_without_rerunning_script(self):
        self.assertEqual(runner.main(["offline-v25-r2"]), 0)
        path, = self.root.glob("r2-offline-*/trace.jsonl")
        result = json.loads(path.with_name("report.json").read_text("utf-8"))
        self.assertEqual(result["completion"], [4, 4])
        self.assertEqual(result["tasks"], [2, 2])
        self.assertEqual(result["external_calls"], 0)
        raw = path.read_text("utf-8")
        for field in ("preview_id", "reasoning_content", "task_id", "source_id", "question_id", "messages"):
            self.assertNotIn(field, raw)
        rows = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual([r["history"] for r in rows], [[], [1], [], [1]])
        self.assertEqual([c["role"] for c in rows[-1]["claims"] if "role" in c], ["line", "line", "total"])
        self.assertIn("183", rows[-1]["answer"])
        self.assertIn("30", rows[1]["answer"])
        with patch.object(controlled.fixtures_r2, "draft", side_effect=AssertionError), \
                patch.object(controlled.fixtures_r2, "review", side_effect=AssertionError):
            compared = replay(path, self.root)
        self.assertEqual(compared["external_calls"], 0)
        self.assertEqual(len(compared["cases"]), 4)
        self.assertTrue(all(c["matched"] and c["passed"] for c in compared["cases"]))
        self.assertEqual(path.read_text("utf-8"), raw)
        with self.assertRaises(TraceError):
            replay(path, self.root, rescore=True)
        for changed in ({"schema_version": 2}, {"contract_version": "v2.5"},
                        {"steps": []}, {"answer": "changed"}, {"turn": 2}):
            modified = [{**rows[0], **changed}, *rows[1:]]
            path.write_text("\n".join(map(json.dumps, modified)), encoding="utf-8")
            with self.assertRaises(TraceError):
                replay(path, self.root)
        self.credential.assert_not_called()
        self.provider.assert_not_called()

    def test_simulated_unknown_usage_in_paid_route_stops_and_marks_skipped(self):
        path, _, args = self.plan()
        self.credential.side_effect = None
        self.credential.return_value = deepseek.create_connection("synthetic-only")
        self.provider.side_effect = None
        response = reply({"answers": []})
        response["usage"].clear()
        self.provider.return_value = response
        self.assertEqual(1, runner.main(args))
        self.assertEqual(2, runner.main(args))
        self.credential.assert_called_once()
        self.provider.assert_called_once()
        report = json.loads(path.with_name("report.json").read_text("utf-8"))
        self.assertEqual(report["unknown_usage"], 1)
        self.assertEqual(report["external_calls"], 1)
        self.assertEqual(report["stop_reason"], "usage_missing")
        self.assertEqual(report["not_run"], ["exit-2", "cost-1", "cost-2"])
        self.assertEqual(report["completion"], [0, 4])
        self.assertNotIn("synthetic-only", path.with_name("trace.jsonl").read_text("utf-8"))

    def test_mocked_provider_batch_and_replay_are_distinct(self):
        path, _, args = self.plan()
        self.credential.side_effect = None
        self.credential.return_value = deepseek.create_connection("synthetic-only")
        outputs = [s for row in controlled._execute() for s in row["steps"]]
        self.assertEqual(len(outputs), 10)
        self.provider.side_effect = [controlled._restore(item, n) for n, item in enumerate(outputs, 1)]
        self.assertEqual(0, runner.main(args))
        self.assertEqual(self.provider.call_count, len(outputs))
        self.assertEqual(self.credential.call_count, 1)
        self.provider.reset_mock()
        self.provider.side_effect = AssertionError
        summary = replay(path.with_name("trace.jsonl"), self.root)
        self.assertEqual(summary["recording_mode"], "live-v25-r2")
        self.assertEqual(summary["external_calls"], 0)
        self.assertTrue(all(row["matched"] and row["passed"] for row in summary["cases"]))
        self.provider.assert_not_called()
