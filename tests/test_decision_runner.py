"""Check opt-in and the real service path with scripted responses only."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.acceptance import decisions
from tests.test_v3_runtime import Wire, YES, packet


class DecisionRunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.output = Path(tmp.name) / "myworkspace"
        for guard in (patch.object(decisions, "OUTPUT", self.output),
                      patch.dict("os.environ", {decisions.KEY_ENV: "offline-fixture-key"}),
                      patch.object(decisions, "getpass", side_effect=AssertionError),
                      patch("socket.getaddrinfo", side_effect=AssertionError),
                      patch("socket.socket", side_effect=AssertionError)):
            guard.start()
            self.addCleanup(guard.stop)

    def test_listing_and_invalid_arguments_cannot_send(self):
        with patch.object(decisions, "DecisionService") as service, \
                redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()):
            self.assertEqual(decisions.main([]), 0)
            self.assertIn("B1", output.getvalue())
            for args in (["--live"], ["--live", "B1", "unknown"], ["--live", "B1", "B1"], ["--li", "B1"],
                         ["--live", "--extended"], ["--live", "--extended", "B1"], ["--live", "N01"], ["--live", "--fresh"], ["--extended", "--fresh"],
                         ["--live", "--fresh", "N01"]):
                with self.assertRaises(SystemExit):
                    decisions.main(args)
            service.assert_not_called()
            self.assertFalse(self.output.exists())

    def test_extended_cases_are_separate_and_only_question_and_material_reach_model(self):
        from hashlib import sha256
        raw = decisions.EXTENDED.read_bytes()
        records = json.loads(raw)
        self.assertEqual([row[0] for row in records], [f"N{n:02}" for n in range(1, 25)])
        with patch.object(decisions, "DecisionService") as service, redirect_stdout(StringIO()) as out:
            self.assertEqual(decisions.main(["--extended"]), 0)
            self.assertIn("N24", out.getvalue())
            self.assertNotIn("B1 账单", out.getvalue())
            service.assert_not_called()
        wire = Wire(["测试回答。〔E1〕", YES])
        with patch("model_api.ModelClient.request", side_effect=wire), redirect_stdout(StringIO()):
            self.assertEqual(decisions.main(["--extended", "--live", "N02"]), 0)
        report, = self.output.glob("decisions-*.jsonl")
        entry = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(entry["case"], "N02")
        self.assertEqual(entry["cases_sha256"], sha256(raw).hexdigest())
        self.assertNotIn(entry["check"], str(wire.calls))
        self.assertEqual({d["id"]: d["text"] for d in packet(wire.calls[0])["documents"]},
                         {"U1": entry["question"], "E1": entry["material"]})

    def run_script(self, wire, expected_exit):
        with patch("model_api.ModelClient.request", side_effect=wire), redirect_stdout(StringIO()):
            self.assertEqual(decisions.main(["--live", "B1", "P2"]), expected_exit)
        report, = self.output.glob("decisions-*.jsonl")
        text = report.read_text(encoding="utf-8")
        self.assertNotIn("offline-fixture-key", text)
        return [json.loads(line) for line in text.splitlines()]

    def test_one_attachment_per_new_session_and_ungraded_answers(self):
        answer = "模拟答复。〔E1〕"
        wire = Wire([answer, YES, answer, YES])
        rows = self.run_script(wire, 0)
        self.assertEqual([r["case"] for r in rows], ["B1", "P2"])
        self.assertEqual(len(wire.calls), 4)
        for row, draft, review in zip(rows, wire.calls[::2], wire.calls[1::2]):
            self.assertEqual(draft["model"], decisions.MODEL)
            self.assertEqual(draft["reasoning_effort"], "low")
            self.assertEqual(review["thinking"], {"type": "disabled"})
            self.assertNotIn(row["check"], str(wire.calls))
            self.assertFalse(packet(draft)["scope"]["web"])
            docs = {doc["id"]: doc["text"] for doc in packet(draft)["documents"]}
            self.assertEqual(docs, {"U1": row["question"], "E1": row["material"]})
            self.assertEqual(row["answer"], answer)
            self.assertEqual(row["citations"][0]["label"], "E1")
            self.assertEqual(row["usage"]["total_tokens"], 1000)
            self.assertEqual(row["manual"], {"risk": None, "error": None, "omission": None})

    def test_timeout_is_recorded_once_and_stops_the_batch(self):
        wire = Wire([TimeoutError("offline-fixture-key")])
        row, = self.run_script(wire, 1)
        self.assertEqual(len(wire.calls), 1)
        self.assertIn("provider_timeout", row["diagnostics"])
        self.assertTrue(row["usage"]["usage_missing"])
        self.assertTrue(row["answer"])
