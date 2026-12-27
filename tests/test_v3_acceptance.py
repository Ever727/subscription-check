"""V3 pilot tests use synthetic wire responses only."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import unittest

from tests.acceptance import v3


class PilotTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_rehearsal_for_both_profiles_never_sends_or_prompts(self):
        with patch("model_api.ModelClient.request", side_effect=AssertionError), \
                patch.object(v3, "getpass", side_effect=AssertionError):
            for provider in v3.PROVIDERS:
                plan = v3.manifest(provider)
                report = v3.record(self.root, plan)
                self.assertEqual(report["api_attempts"], 0)
                self.assertEqual(report["stop"], "")
                self.assertEqual(len(report["requests"]), 8)
                self.assertTrue(all(row["grade"] == "模拟流程通过" for row in report["turns"].values()))
                for request in report["requests"]:
                    if request["phase"] == "agent":
                        self.assertIn("calculate", request["tools"])
                    else:
                        self.assertEqual(request["tools"], [])
                cost = report["turns"]["cost-2"]
                self.assertIn("3 × 16 + 5 × 27 = 183 元", cost["answer"])
                self.assertNotIn("{{calc", cost["answer"])
                self.assertEqual(cost["calculations"], [{"expression": "3*16+5*27", "value": "183.00"}])

    def test_rehearsal_requires_rendering_before_review(self):
        raw = v3._fake("cost-2", {"phase": "agent"})
        draft = raw["choices"][0]["message"]["content"]
        self.assertIn("{{calc:3*16+5*27}}", draft)
        self.assertNotIn("183", draft)
        for candidate in (draft, v3.REPLAY["cost-2"].replace("183", "184")):
            with self.assertRaises(ValueError):
                v3._fake("cost-2", {"phase": "review", "candidate": candidate})

    def test_changed_or_reused_plan_rejected_before_credentials(self):
        folder, approval = v3.prepare(self.root, "paratera")
        original = (folder / "plan.json").read_bytes()
        (folder / "plan.json").write_bytes(original.replace(b'"web": false', b'"web": true'))
        with self.assertRaises(ValueError):
            v3.claim(self.root, approval)
        (folder / "plan.json").write_bytes(original)
        with patch.object(v3, "skill_version", return_value="changed"), self.assertRaises(ValueError):
            v3.claim(self.root, approval)
        _, plan = v3.claim(self.root, approval)
        self.assertTrue(plan["live"])
        with self.assertRaises(FileExistsError):
            v3.claim(self.root, approval)
        with self.assertRaises(ValueError):
            v3.Batch(plan)
        with self.assertRaises(ValueError):
            v3.Batch(v3.manifest("deepseek"), request=object())

    def test_interrupted_or_unmetered_call_cannot_restart_or_expose_private_fields(self):
        for outcome in ("timeout", "unknown", "threshold"):
            folder, approval = v3.prepare(self.root, "deepseek")
            _, plan = v3.claim(self.root, approval)
            calls = []

            def intercept(url, body, **kwargs):
                self.assertEqual(url, plan["endpoint"])
                self.assertNotIn(v3.RUBRIC["cost-1"], str(body))
                calls.append(1)
                if outcome == "timeout":
                    raise TimeoutError
                raw = v3._fake("cost-1", {"phase": "agent"})
                raw["choices"][0]["message"]["reasoning_content"] = "private-sentinel"
                raw["usage"] = {} if outcome == "unknown" else {"total_tokens": 120_000}
                return raw

            report = v3.record(folder, plan, intercept)
            self.assertEqual(calls, [1])
            self.assertEqual(report["api_attempts"], 1)
            self.assertIn(report["stop"], ("request_failed", "usage_missing", "token_limit"))
            self.assertEqual(report["turns"]["cost-2"]["grade"], "未执行")
            self.assertNotIn("private-sentinel", json.dumps(report))
