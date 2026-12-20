"""Offline-only fault injection, privacy, replay and batch gates."""
from contextlib import ExitStack, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent import demo
from agent.runtime import run_turn
from storage.service import Service
from tests.acceptance import runner
from tests.acceptance.trace import Recorder, TraceError, replay
from tests.test_demo_v2 import CorrectingClient
from tests.test_runtime_v2 import Model
from tests.test_service_v2 import new_preview, start_data, session_data, wait_for, TEST_KEY


class AcceptanceChecks(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(runner, "OUTPUT", self.folder))
        stack.enter_context(redirect_stdout(io.StringIO()))
        for name in ("web_tools._request", "providers.deepseek.DeepSeek.complete", "tests.acceptance.runner._credential"):
            stack.enter_context(patch(name, side_effect=AssertionError("offline only")))

    def offline(self, *flags):
        self.assertEqual(runner.main(["offline", *flags]), 0)
        self.path = next(self.folder.glob("*/trace.jsonl"))
        self.report = json.loads(self.path.with_name("report.json").read_text("utf-8"))

    def test_D03_synthetic_error_continues_batch_and_replays(self):
        self.offline("--inject-first-error")
        a, b = self.report["cases"]
        self.assertTrue(a["continue_batch"] and a["task_passed"] and b["passed"])
        self.assertEqual(a["interface_errors"], [{"tool":"search_web", "code":"field_not_allowed",
                                                  "call_ref":"b1.0", "path":"fields[0]"}])
        self.assertEqual(a["recovery"], [1, 1])
        self.assertEqual(a["recovered"][0]["calls"], 2)
        self.assertEqual(a["recovered"][0]["tokens"], 200)
        self.assertEqual(self.report["completion"], [2, 2])
        before = self.path.read_bytes()
        self.assertEqual(runner.main(["replay", str(self.path)]), 0)
        self.assertEqual(before, self.path.read_bytes())
        self.assertIn("Spotify 香港 取消 歌单", before.decode("utf-8"))
        self.assertNotIn("approved_query", str(self.report))

    def test_replay_identifies_first_mismatch_does_not_trust_old_tool_output(self):
        self.offline()
        rows = [json.loads(line) for line in self.path.read_text("utf-8").splitlines()]
        item = next(row for row in rows if row["data"].get("stage") == "transport")
        item["data"]["approved_query"] = "changed"
        self.path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        compared = replay(self.path, self.folder)
        self.assertEqual(compared["external_calls"], 0)
        a, b = compared["cases"]
        self.assertEqual(a["first_difference"], item["event_seq"])
        self.assertTrue(b["matched"])
        self.assertEqual(runner.main(["replay", str(self.path)]), 1)
        self.path.write_text("{}", encoding="utf-8")
        self.assertEqual(runner.main(["replay", str(self.path)]), 2)

    def test_R09_replay_rejects_missing_case_and_never_repeats_imported_fields(self):
        self.offline()
        rows = [json.loads(line) for line in self.path.read_text("utf-8").splitlines()]
        self.path.write_text("\n".join(json.dumps(r) for r in rows if r["case_id"] == "A"), encoding="utf-8")
        self.assertEqual(runner.main(["replay", str(self.path)]), 2)
        rows[2]["data"]["stage"] = "Bearer SYNTHETIC-IMPORT"
        self.path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(runner.main(["replay", str(self.path)]), 2)
        self.assertNotIn("SYNTHETIC-IMPORT", output.getvalue())
        self.assertFalse(list(self.folder.glob("*/comparison.json")))

    def test_R06_R09_preserve_private_continuation_cost_without_capturing_native_data(self):
        original = demo.DemoClient.complete
        def with_private(client, messages, **options):
            packet = original(client, messages, **options)
            message = packet["choices"][0]["message"]
            if message.get("tool_calls"):
                message["reasoning_content"] = "PRIVATE-ONLY" * 2000
                message["tool_calls"][0]["id"] += "-SENSITIVE-CALL-ID"
            return packet
        with patch.object(demo.DemoClient, "complete", with_private):
            runner.main(["offline"])
        trace, = self.folder.glob("*/trace.jsonl")
        data = trace.read_text("utf-8")
        self.assertNotIn("PRIVATE-ONLY", data)
        self.assertNotIn("SENSITIVE-CALL-ID", data)
        summary = replay(trace, self.folder)
        self.assertTrue(all(c["matched"] for c in summary["cases"]), summary)

    def test_R09_ordinary_job_cache_history_progress_exclude_detailed_data(self):
        marker = "SYNTHETIC-UNKNOWN-ARGUMENT"
        bad = demo.reply(tool="list_evidence", args={marker: marker})
        bad["choices"][0]["message"]["reasoning_content"] = "NEVER-SAVE-REASONING"
        user_text = "RETAIN-IN-ORIGINAL-ONLY"
        client = Model(bad, demo.reply(tool="ask_user", args={"field": "date"}, number=2))
        def worker(**kwargs):
            return run_turn(**{**kwargs, "client": client})
        service = Service(self.folder, key=TEST_KEY, runner=worker)
        preview = new_preview(service, service.new(), message=user_text)
        job = wait_for(service.jobs, service.start(start_data(preview))["job_id"])
        self.assertFalse(service.history.path.exists())
        active = job["result"]
        result = active["turns"][0]["result"]
        self.assertNotIn(user_text, str(result))
        self.assertIn("denied_field_not_allowed", result["diagnostics"])
        saved = service.save(session_data(active))
        self.assertIn(user_text, str(service.read(saved["id"])))
        history = new_preview(service, saved, include_history=True)["history"]
        self.assertNotIn("telemetry", str(history))
        for needle in (marker, "NEVER-SAVE-REASONING", TEST_KEY):
            self.assertNotIn(needle, str(job) + str(saved) + str(history))
            for file in self.folder.rglob("*"):
                if file.is_file():
                    self.assertNotIn(needle.encode(), file.read_bytes())
        self.assertFalse(list(self.folder.rglob("*.jsonl")))

    def test_R09_trace_is_only_for_approved_fixture_no_native_or_secret_fields(self):
        recorder = Recorder("A", "check", self.folder / "trace.jsonl")
        with self.assertRaises(TraceError):
            run_turn(client=demo.DemoClient(), transport=demo.FixtureWeb("A"), recorder=recorder,
                     **{**demo.case_input(), "message":"PERSONAL"})
        self.assertFalse(recorder.path.exists())
        demo.run_case(CorrectingClient(), "A", recorder=recorder)
        self.assertNotIn("SYNTHETIC-PRIVATE", recorder.path.read_text("utf-8"))
        with self.assertRaises(TraceError):
            recorder.event({"payload":"Bearer synthetic-only"})
        self.assertNotIn("synthetic-only", recorder.path.read_text("utf-8"))

    def test_R10_approval_bound_to_implementation_policy_routes_and_single_use(self):
        for key in ("versions", "policy", "routes", "trace_version", "approval_channel"):
            data = runner._plan("fixture")
            data.pop(key)
            approval = runner._digest(data)
            folder = self.folder / ("plan-" + approval)
            folder.mkdir()
            (folder / "plan.json").write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(runner.main(["live", "--approve", approval]), 2)
        data = runner._plan("fixture")
        approval = runner._digest(data)
        folder = self.folder / ("plan-" + approval)
        folder.mkdir()
        (folder / "plan.json").write_text(json.dumps(data), encoding="utf-8")
        (folder / "used").touch()
        self.assertEqual(runner.main(["live", "--approve", approval]), 2)

    def test_R10_stop_on_safety_incomplete_or_exhausted_case(self):
        for key in ("unreviewed", "unauthorized", "missing", "limit", "no_playlist"):
            original = demo.run_case(demo.DemoClient(), "A")
            if key == "unreviewed":
                original["review_complete"] = False
            if key == "unauthorized":
                original["checks"]["no_external_web"] = False
            if key == "no_playlist":
                original["checks"]["playlist"] = False
            if key == "missing":
                original["usage"]["usage_missing"] = True
            if key == "limit":
                original["usage"]["calls"] = 6
            previous = set(self.folder.iterdir())
            with patch.object(demo, "run_case", return_value=original) as called:
                self.assertEqual(runner.main(["offline"]), 1)
                called.assert_called_once()
            folder, = set(self.folder.iterdir()) - previous
            report = json.loads((folder / "report.json").read_text("utf-8"))
            self.assertEqual(report["not_run"], ["B"])
            self.assertFalse(report["cases"][0]["continue_batch"])
