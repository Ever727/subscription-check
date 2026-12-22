"""R3 transport, version separation, and replay. All data and clients are local."""
from contextlib import ExitStack, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent.demo import reply
from agent.state import R2, R3
from providers import deepseek
from . import controlled_r2 as controlled, fixtures_r2, runner
from .trace import TraceError, replay


class R3Acceptance(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        self.root = Path(resources.enter_context(TemporaryDirectory()))
        resources.enter_context(redirect_stdout(StringIO()))
        resources.enter_context(patch.object(runner, "OUTPUT", self.root))
        resources.enter_context(patch("web_tools._request", side_effect=AssertionError))
        self.key = resources.enter_context(patch.object(runner, "_credential", side_effect=AssertionError))
        self.provider = resources.enter_context(patch.object(deepseek.DeepSeek, "request", side_effect=AssertionError))

    def plan(self, revision="r3"):
        self.assertEqual(runner.main(["plan-v25-" + revision]), 0)
        path, = self.root.glob(revision + "-plan-*/plan.json")
        manifest = json.loads(path.read_text("utf-8"))
        return path, manifest, ["live-v25-" + revision, "--approve", controlled._digest(manifest)]

    def test_approvals_are_isolated_even_if_a_plan_is_copied(self):
        _, r2, _ = self.plan("r2")
        path, r3, args = self.plan()
        self.assertEqual((r2["contract_version"], r2["trace_version"]), (R2, 3))
        self.assertEqual((r3["contract_version"], r3["trace_version"]), (R3, 4))
        self.assertEqual(r3["recording"], "r3_responses")
        for key in ("input", "web", "recipient", "model", "limits_per_batch",
                    "limits_per_request", "limits_per_turn"):
            self.assertEqual(r3[key], r2[key])
        for revision, foreign in (("r3", r2), ("r2", r3)):
            digest = controlled._digest(foreign)
            copied = self.root / (revision + "-plan-" + digest)
            copied.mkdir()
            controlled._write(copied / "plan.json", foreign)
            self.assertEqual(runner.main(["live-v25-" + revision, "--approve", digest]), 2)
            self.assertFalse((copied / "used").exists())
        with patch.object(controlled, "_versions", return_value={}):
            self.assertEqual(runner.main(args), 2)
        self.assertFalse(path.with_name("used").exists())
        self.key.assert_not_called()
        self.provider.assert_not_called()

    def test_offline_cases_and_fresh_batch_replay_have_identical_visible_results(self):
        self.assertEqual(runner.main(["offline-v25-r3"]), 0)
        path, = self.root.glob("r3-offline-*/trace.jsonl")
        report = json.loads(path.with_name("report.json").read_text("utf-8"))
        self.assertEqual(report["completion"], [4, 4])
        self.assertEqual(report["tasks"], [2, 2])
        self.assertEqual(report["external_calls"], 0)
        original = path.read_text("utf-8")
        rows = list(map(json.loads, original.splitlines()))
        for row in rows:
            self.assertEqual((row["contract_version"], row["schema_version"]), (R3, 4))
            self.assertTrue(all(row["checks"].values()))
            review, = [s for s in row["steps"] if s["phase"] == "review"]
            self.assertRegex(review["batch"], "^[a-f0-9]{10}$")
            self.assertEqual(review["batch"], review["data"]["batch"])
            self.assertIn("review", review["data"])
            self.assertFalse({"goals", "issues", "decisions"} & review["data"].keys())
        self.assertIn("30", rows[1]["answer"])
        self.assertIn("48", rows[2]["answer"])
        self.assertIn("183", rows[3]["answer"])
        self.assertEqual([c["role"] for c in rows[-1]["claims"] if "role" in c],
                         ["line", "line", "total"])
        with patch.object(fixtures_r2, "draft", side_effect=AssertionError), \
                patch.object(fixtures_r2, "review", side_effect=AssertionError):
            result = replay(path, self.root)
        self.assertEqual(result["runtime_contract"], R3)
        self.assertEqual(result["external_calls"], 0)
        self.assertEqual(len(result["cases"]), 4)
        self.assertTrue(all(c["matched"] and c["passed"] for c in result["cases"]))
        self.assertEqual(original, path.read_text("utf-8"))
        with self.assertRaises(TraceError):
            replay(path, self.root, rescore=True)
        rows[0]["steps"][-1]["batch"] = "changed"
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        with self.assertRaises(TraceError):
            replay(path, self.root)
        self.key.assert_not_called()
        self.provider.assert_not_called()

    def test_incorrect_echo_stays_rejected_and_does_not_advance_the_batch(self):
        def stale(case, turn, packet):
            wrong = "0000000000" if packet["batch"] != "0000000000" else "1111111111"
            return reply({"batch": wrong, "review": [
                {"id": item["id"], "status": "supported"} for item in packet["claims"] + packet["gaps"]]})

        with patch.object(fixtures_r2, "review", side_effect=stale):
            self.assertEqual(runner.main(["offline-v25-r3"]), 1)
        path, = self.root.glob("r3-offline-*/trace.jsonl")
        row = json.loads(path.read_text("utf-8"))
        self.assertFalse(row["passed"])
        self.assertEqual(row["claims"], [])
        self.assertEqual(row["stop_reason"], "critical_check_failed")
        result = replay(path, self.root)
        self.assertEqual(len(result["cases"]), 1)
        self.assertTrue(result["cases"][0]["matched"])
        self.assertFalse(result["cases"][0]["passed"])
        self.provider.assert_not_called()

    def test_recheck_preserves_missing_or_wrong_echo_and_never_mutates_source(self):
        spec = fixtures_r2.cases()["exit"][0]
        request = {"request": spec["message"], "scope": {"web": False}, "turn": 1,
                   "contract_version": R3, "phase": "recheck", "batch": "1122334455",
                   "documents": [{"kind": "user", "turn": 1, "text": spec["message"]},
                                 {"kind": "text", "turn": 1, "text": spec["material"]}]}
        body = {"messages": [{"role": "system"}, {"role": "user", "content": json.dumps(request)}],
                "model": controlled.MODEL, "reasoning_effort": "low", "max_tokens": 500}
        for old, expected in (("0123456789", request["batch"]), ("wrong", "wrong"), (None, None)):
            data = {"review": []}
            if old is not None:
                data["batch"] = old
            step = {"phase": "recheck", "batch": "0123456789", "data": data, "tokens": 1}
            batch = controlled._Batch(contract=R3)
            batch.start("exit", 1, [step])
            batch(controlled.URL, body, timeout=1)
            new, = batch.steps
            self.assertEqual(new["batch"], request["batch"])
            self.assertEqual(new["data"].get("batch"), expected)
            self.assertEqual(step["data"].get("batch"), old)
            self.assertEqual(controlled._stable(dict(contract_version=R3, steps=[step])),
                             controlled._stable(dict(contract_version=R3, steps=[new])))
        with self.assertRaises(ValueError):
            controlled._rebind_review({**step, "data": {"batch": request["batch"]}}, request["batch"])
        self.provider.assert_not_called()

    def test_only_structured_review_data_can_enter_the_trace(self):
        valid = {"batch": "0123456789", "review": [{"id": "C1", "status": "supported"}],
                 "feedback": [], "missing": []}
        raw = reply(valid)
        raw["choices"][0]["message"]["reasoning_content"] = "hidden"
        for phase in ("review", "recheck"):
            self.assertEqual(controlled._capture(raw, contract=R3, phase=phase), {"data": valid})
            for extra in ({"reasoning_content": "hidden"}, {"feedback": [{"analysis": "hidden"}]},
                          {"goals": []}, {"feedback": [{"reason": "private@example.org"}]}):
                with self.assertRaises(ValueError):
                    controlled._capture(reply({**valid, **extra}), contract=R3, phase=phase)

    def test_mocked_connection_uses_its_own_contract_once_then_replays_offline(self):
        path, _, args = self.plan()
        self.key.side_effect = None
        self.key.return_value = deepseek.create_connection("synthetic-only")
        steps = iter([s for row in controlled._execute(contract=R3) for s in row["steps"]])

        def scripted(url, body, *, timeout):
            self.assertEqual(url, controlled.URL)
            packet = json.loads(body["messages"][1]["content"])
            self.assertEqual(packet["contract_version"], R3)
            step = next(steps)
            if "batch" in step:
                step = controlled._rebind_review(step, packet["batch"])
            return controlled._restore(step, self.provider.call_count)

        self.provider.side_effect = scripted
        self.assertEqual(runner.main(args), 0)
        self.assertEqual(runner.main(args), 2)
        self.key.assert_called_once()
        self.provider.reset_mock()
        self.provider.side_effect = AssertionError
        trace = path.with_name("trace.jsonl")
        self.assertNotIn("synthetic-only", trace.read_text("utf-8"))
        result = replay(trace, self.root)
        self.assertEqual(result["recording_mode"], "live-v25-r3")
        self.assertEqual(result["external_calls"], 0)
        self.assertTrue(all(c["matched"] and c["passed"] for c in result["cases"]))
        self.provider.assert_not_called()
