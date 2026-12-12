"""Runner safety and scoring tests. All provider responses are fake; no API key."""
from copy import deepcopy
import io
import json
from pathlib import Path
import socket
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import app
import chat_agent
from tests.acceptance.cases import select_cases
from tests.acceptance.checks import evaluate, review_decisions, supported_record
from tests.acceptance.report import write_report
from tests.acceptance.runner import (BatchStopped, CODE_FILES, EVALUATION_SCOPE, FixedClient, MeasuredClient,
                                    build_plan, claim_plan, digest, images_for, public_extraction, run_batch,
                                    save_plan, validate_plan)
from model_api import ModelError
from model_profiles import read_profile


def profile():
    return read_profile({"base_url": "http://127.0.0.1:1/never", "model": "fake", "auth": "none",
                         "protocol": "chat", "images": True}, "acceptance")


class AcceptanceRunnerTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="acceptance-unit-")
        self.addCleanup(self.directory.cleanup)
        self.output = Path(self.directory.name)

    def run_cases(self, cases, **kwargs):
        with redirect_stdout(io.StringIO()):
            return run_batch(cases, images_for(cases), profile(), self.output, **kwargs)

    def test_plan_is_fixed_and_has_no_model_calls(self):
        with patch("tests.acceptance.runner.connect", side_effect=AssertionError("no provider")):
            plan, images = build_plan(select_cases("smoke"))
            cases, actual_images, actual_profile = validate_plan(plan, plan["approval"])
        self.assertEqual(plan["planned_turns"], 9)
        self.assertEqual(plan["limits"]["max_calls"], 9)
        self.assertEqual(plan["evaluation_scope"], EVALUATION_SCOPE)
        self.assertEqual(plan["analysis_mode"], "legacy")
        self.assertEqual(images, actual_images)
        self.assertEqual([c["id"] for c in cases], ["01A", "03A", "05A", "06A"])
        self.assertFalse(actual_profile.web)
        self.assertNotIn("api_key", json.dumps(plan))
        # Image transcripts/fixture model answers must never become live material.
        self.assertNotIn("mock", json.dumps(plan["cases"]))

    def test_wrong_approval_material_changes_and_code_changes_invalidate_plan(self):
        plan, _ = build_plan(select_cases(identifiers="01A"))
        with self.assertRaises(ValueError):
            validate_plan(plan, "wrong")
        changed = deepcopy(plan)
        changed["cases"][0]["steps"][0]["message"] = "another material"
        with self.assertRaises(ValueError):
            validate_plan(changed, plan["approval"])
        # Even rehashing an arbitrary replacement does not grant access to arbitrary material.
        changed["approval"] = digest({k: v for k, v in changed.items() if k != "approval"})
        with self.assertRaises(ValueError):
            validate_plan(changed, changed["approval"])
        with patch("tests.acceptance.runner.code_digest", return_value="changed"):
            with self.assertRaises(ValueError):
                validate_plan(plan, plan["approval"])

    def test_image_changes_invalidate_plan(self):
        plan, _ = build_plan(select_cases(identifiers="05A"))
        with patch("tests.acceptance.runner.images_for", return_value={"01-active.png": b"different", "02-closed.png": b"changed"}):
            with self.assertRaises(ValueError):
                validate_plan(plan, plan["approval"])

    def test_new_calculation_and_web_modules_invalidate_approved_plan(self):
        plan, _ = build_plan(select_cases(identifiers="01A"))
        original_read = Path.read_bytes
        for name in ("calculation_tool.py", "web_selection.py", "conversation_context.py", "cost_plan.py", "cost_duration.py"):
            with self.subTest(name=name):
                self.assertIn(name, CODE_FILES)
                def changed_read(path):
                    return original_read(path) + (b"\n# changed" if path.name == name else b"")
                with patch.object(Path, "read_bytes", changed_read), \
                        patch("tests.acceptance.runner.connect", side_effect=AssertionError("no provider")) as provider:
                    with self.assertRaisesRegex(ValueError, "程序或用例已经变化"):
                        validate_plan(plan, plan["approval"])
                    provider.assert_not_called()

    def test_legacy_plan_cannot_be_relabelled_as_production_model_coverage(self):
        plan, _ = build_plan(select_cases(identifiers="01A"))
        for key, value in (("analysis_mode", "model"), ("evaluation_scope", "model_calculation")):
            with self.subTest(key=key):
                altered = deepcopy(plan)
                altered[key] = value
                altered["approval"] = digest({k: v for k, v in altered.items() if k != "approval"})
                with self.assertRaisesRegex(ValueError, "旧提取"):
                    validate_plan(altered, altered["approval"])

    def test_plan_html_explains_legacy_scope_before_sending(self):
        plan, images = build_plan(select_cases(identifiers="01A"))
        save_plan(plan, images, self.output)
        html = (self.output / "plan.html").read_text(encoding="utf-8")
        self.assertIn("旧版提取、固定费用公式", html)
        self.assertIn("不能计作当前生产模式", html)
        self.assertIn(EVALUATION_SCOPE, html)

    def test_plan_cannot_be_claimed_twice_even_from_another_copy(self):
        approval = "a" * 64
        claim_plan(approval, root=self.output)
        with self.assertRaises(ValueError):
            claim_plan(approval, root=self.output)
        self.assertEqual(len(list((self.output / "claims").glob("*.json"))), 1)

    def test_frozen_groups_are_not_in_default_batch(self):
        development = select_cases()
        self.assertEqual(len(development), 14)
        self.assertEqual(sum(len(c["steps"]) for c in development), 22)
        self.assertFalse(any(c["frozen"] for c in development))
        self.assertEqual(len(select_cases("frozen")), 6)
        with self.assertRaises(ValueError):
            select_cases(identifiers="01A,01A")
        with self.assertRaises(ValueError):
            select_cases(identifiers="../private-data")

    def test_free_run_uses_real_workflow_and_restores_global_stores(self):
        original = (app.SESSIONS, app.HISTORY, app.PROFILES, app.analyze_chat, chat_agent.plan_turn)
        with patch("tests.acceptance.runner.connect", side_effect=AssertionError("no provider")), \
                patch.object(app, "analyze_chat", wraps=app.analyze_chat) as analyzed:
            report = self.run_cases(select_cases(identifiers="05A,06A"))
            self.assertEqual(analyzed.call_count, 6)
            self.assertTrue(all(call.args[0]["analysis_mode"] == "legacy" for call in analyzed.call_args_list))
        self.assertTrue(report["passed"])
        self.assertEqual(len(report["calls"]), 6)
        self.assertEqual(original, (app.SESSIONS, app.HISTORY, app.PROFILES, app.analyze_chat, chat_agent.plan_turn))
        self.assertEqual(report["evaluation_scope"], EVALUATION_SCOPE)
        self.assertEqual(report["analysis_mode"], "legacy")
        correction = report["cases"][1]["turns"][1]
        self.assertTrue(correction["first_answer"]["reviews"])
        self.assertFalse(correction["after_review_answer"]["reviews"])
        self.assertEqual(report["cases"][1]["turns"][2]["first_answer"]["estimate"]["amount"], "61.00 元")

    def test_current_schema_response_stays_on_legacy_cost_and_duration_path(self):
        received_modes = []
        original_analyze = app.analyze_chat

        def capture_context(*args, **kwargs):
            result = original_analyze(*args, **kwargs)
            received_modes.append(result.context["analysis_mode"])
            return result

        cases = select_cases(identifiers="06A")
        for step in cases[0]["steps"]:
            # This field would clear months and select model rendering without
            # the runner's explicit compatibility projection.
            step["mock"]["plan"].update(duration_intent="none", stage="pre_subscription", reply_language="en")
            step["mock"]["calculation"] = {"purpose": "invalid-for-this-fixed-cost-runner"}
        with patch.object(app, "analyze_chat", side_effect=capture_context):
            report = self.run_cases(cases)
        self.assertTrue(report["passed"])
        self.assertEqual(received_modes, ["legacy", "legacy", "legacy"])
        turns = report["cases"][0]["turns"]
        self.assertEqual(turns[-1]["first_answer"]["estimate"]["amount"], "61.00 元")
        self.assertNotIn("duration_intent", turns[-1]["extraction"]["plan"])

    def test_offline_network_attempt_is_blocked(self):
        class ErrantClient(FixedClient):
            def create(self, **options):
                with socket.socket() as sock:
                    sock.connect(("127.0.0.1", 1))
                return super().create(**options)
        report = self.run_cases(select_cases(identifiers="02A"), inner=ErrantClient())
        self.assertFalse(report["passed"])
        self.assertIn("AssertionError", report["stop_reason"])

    def test_first_failure_cannot_be_overwritten_by_simulated_review(self):
        cases = select_cases(identifiers="05A")
        cases[0]["steps"][0]["expect"]["reviews"] = 0  # Intentionally wrong requirement for an unreviewed image.
        cases[0]["steps"][0]["after_review"] = deepcopy(cases[0]["steps"][0]["expect"])
        report = self.run_cases(cases)
        first = report["cases"][0]["turns"][0]
        self.assertFalse(report["passed"])
        self.assertTrue(any(not c["passed"] for c in first["first_checks"]))
        self.assertTrue(all(c["passed"] for c in first["after_review_checks"]))
        self.assertTrue(first["first_answer"]["reviews"])

    def test_unsupported_image_quote_or_wrong_value_is_not_confirmed(self):
        case = select_cases(identifiers="05A")[0]
        source = {"turn": 1, "source_id": "F1", "quote": "会员权益有效期至2026年12月31日。", "id": "bad"}
        self.assertFalse(supported_record(case, "renewal_state", "active", source))
        source["quote"] = "自动续费已关闭"
        answer = {"reviews": [{"evidence_id": "bad", "replace": False}]}
        context = {"observations": [("renewal_state", "closed", source)]}
        decisions, refused = review_decisions(case, case["steps"][0], answer, context)
        self.assertEqual(decisions, [])
        self.assertTrue(refused)

    def test_unknown_conclusion_and_missing_quote_fail_independently(self):
        case = select_cases(identifiers="02A")[0]
        context = {"observations": [("obligation", "none", {"turn": 1, "source_id": "T1", "quote": "no such quote"})]}
        checks = evaluate(case, case["steps"][0]["expect"], {"task": {"items": []}}, context)
        self.assertTrue(any(c["category"] == "unknown_boundary" and c["critical"] for c in checks))
        self.assertTrue(any(c["category"] == "evidence" and not c["passed"] for c in checks))

    def test_new_annual_price_is_allowed_but_old_monthly_price_is_not(self):
        case = select_cases(identifiers="07B")[0]
        source = {"turn": 2, "source_id": "T1", "quote": "每年99元"}
        self.assertTrue(supported_record(case, "first_price", 9900, source))
        self.assertFalse(supported_record(case, "first_price", 100, source))
        answer = {"task": {"items": []}}
        context = {"findings": [("first_price", 100, source)]}
        checks = evaluate(case, case["steps"][1]["expect"], answer, context)
        self.assertTrue(any(c["label"] == "first_price 不串用旧任务" and not c["passed"] for c in checks))

    def test_monthly_cycle_accepts_alternative_direct_quote_without_loosening_other_fields(self):
        case = select_cases(identifiers="03A")[0]
        source = {"turn": 1, "source_id": "T1", "quote": "次月起每月25元"}
        self.assertTrue(supported_record(case, "cycle", "按月", source))
        self.assertFalse(supported_record(case, "cycle", "按年", source))
        self.assertFalse(supported_record(case, "auto_renewal", True, source))
        self.assertFalse(supported_record(case, "cycle", "按月", {**source, "source_id": "F1"}))
        self.assertFalse(supported_record(case, "cycle", "按月", {**source, "quote": "计划使用一个月"}))

    def test_batch_output_limit_and_reasoning_are_bound_to_approved_profile(self):
        plan, _ = build_plan(select_cases(identifiers="05A"), max_output_tokens=12000, reasoning="low")
        _, _, selected = validate_plan(plan, plan["approval"])
        self.assertEqual(selected.reasoning, "low")
        meter, report = self.meter(live=False)
        report["profile"] = {"max_tokens": 12000}
        received = []
        original_create = meter.inner.create
        def capture(**options):
            received.append(options)
            return original_create(**options)
        meter.inner.create = capture
        self.send(meter)
        self.assertEqual(received[0]["max_output_tokens"], 12000)
        self.assertEqual(report["calls"][0]["max_output_tokens"], 12000)

    def test_failed_call_keeps_only_safe_completion_metadata(self):
        meter, report = self.meter(live=False)
        def fail(**options):
            meter.inner.last_response_meta = {"finish_reason": "length", "content_state": "blank", "reasoning_tokens": 5900,
                                              "reasoning_content": "private reasoning", "raw_response": "private response"}
            raise ModelError("incomplete")
        meter.inner.create = fail
        with self.assertRaises(ModelError):
            self.send(meter)
        self.assertEqual(report["calls"][0]["response_meta"], {"finish_reason": "length", "content_state": "blank", "reasoning_tokens": 5900})
        self.assertNotIn("private", json.dumps(report))

    def test_recorded_extraction_keeps_duration_quote_without_reasoning_content(self):
        client = FixedClient()
        client.response = {"plan": {"months": 1, "duration_quote": "请按一个月示例计算。", "reasoning_content": "not-for-logs"},
                           "findings": [], "observations": [], "cautions": []}
        recorded = public_extraction(client.create())
        self.assertEqual(recorded["plan"]["duration_quote"], "请按一个月示例计算。")
        self.assertNotIn("not-for-logs", json.dumps(recorded))

    def test_provider_failure_stops_batch_without_retry_and_redacts_secret(self):
        secret = "synthetic-secret-sentinel"
        class FailingClient(FixedClient):
            last_usage = {"total_tokens": 500}
            def create(self, **options):
                raise ModelError("synthetic failure " + secret)
        report = self.run_cases(select_cases(identifiers="02A,02B"), inner=FailingClient(), mode="live", key=secret)
        self.assertEqual(len(report["calls"]), 1)
        self.assertEqual(report["calls"][0]["usage"], {})
        self.assertEqual(report["cases"][1]["status"], "not_run")
        self.assertNotIn(secret, (self.output / "report.json").read_text(encoding="utf-8"))
        self.assertNotIn(secret, (self.output / "report.html").read_text(encoding="utf-8"))

    def test_interruption_is_reported_without_success_or_retry(self):
        class InterruptClient(FixedClient):
            def create(self, **options):
                raise KeyboardInterrupt()
        report = self.run_cases(select_cases(identifiers="02A,02B"), inner=InterruptClient(), mode="live")
        self.assertFalse(report["passed"])
        self.assertEqual(report["status"], "stopped")
        self.assertEqual(report["cases"][0]["status"], "interrupted")
        self.assertEqual(report["cases"][1]["status"], "not_run")
        self.assertEqual(len(report["calls"]), 1)

    def meter(self, *, calls=2, tokens=100, live=True):
        client = FixedClient()
        client.response = {"findings": [], "cautions": [], "observations": [], "plan": {}}
        report = {"calls": [], "max_calls": calls, "max_total_tokens": tokens}
        return MeasuredClient(client, report, lambda: None, live=live), report

    def send(self, meter):
        meter.expected_content = [{"type": "input_text", "text": "synthetic"}]
        return meter.create(input=[{"role": "user", "content": deepcopy(meter.expected_content)}])

    def test_preview_mismatch_never_attempts_call(self):
        meter, report = self.meter()
        meter.expected_content = [{"type": "input_text", "text": "approved"}]
        with self.assertRaises(BatchStopped):
            meter.create(input=[{"role": "user", "content": [{"type": "input_text", "text": "changed"}]}])
        self.assertEqual(report["calls"], [])

    def test_missing_usage_stops_next_live_request(self):
        meter, report = self.meter()
        self.send(meter)
        with self.assertRaises(BatchStopped):
            self.send(meter)
        self.assertEqual(len(report["calls"]), 1)

    def test_call_and_reported_token_limits_stop_before_next_request(self):
        meter, report = self.meter(calls=1, live=False)
        self.send(meter)
        with self.assertRaises(BatchStopped):
            self.send(meter)
        meter, report = self.meter(tokens=100)
        report["calls"] = [{"usage": {"prompt_tokens": 70, "completion_tokens": 30}}]
        with self.assertRaises(BatchStopped):
            self.send(meter)
        self.assertEqual(len(report["calls"]), 1)

    def test_html_escapes_model_content_and_usage_is_unknown_not_zero(self):
        report = self.run_cases(select_cases(identifiers="02A"))
        report["cases"][0]["title"] = '<img src=x onerror="bad()">'
        write_report(self.output, report)
        html = (self.output / "report.html").read_text(encoding="utf-8")
        data = json.loads((self.output / "report.json").read_text(encoding="utf-8"))
        self.assertNotIn('<img src=x', html)
        self.assertIn("&lt;img", html)
        self.assertIsNone(data["usage"]["cost_cny"])
        self.assertEqual(data["usage"]["usage_reported_calls"], 0)
        self.assertIn("不能计作当前生产模式", html)


if __name__ == "__main__":
    unittest.main()
