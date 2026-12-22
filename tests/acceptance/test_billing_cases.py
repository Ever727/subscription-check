"""Controlled fee-plan acceptance. Every provider and web transport is disabled."""
from contextlib import ExitStack, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent import demo
from agent.budget import BudgetExceeded
from . import billing_cases, runner, scenarios
from .trace import PRIVATE, Recorder, TraceError, replay


def read(path):
    return json.loads(path.read_text("utf-8"))


class BillingAcceptance(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(runner, "OUTPUT", self.root))
        for name in ("_credential", "DeepSeek"):
            stack.enter_context(patch.object(runner, name, side_effect=AssertionError("no provider")))
        stack.enter_context(patch("web_tools._request", side_effect=AssertionError("no network")))

    def offline(self, code=0, batch="billing"):
        before = set(self.root.iterdir())
        self.assertEqual(runner.main(["offline", "--case", batch]), code)
        folder, = set(self.root.iterdir()) - before
        return folder

    def test_stage_duration_ref_is_only_for_explicit_term(self):
        for case in scenarios.BILLING:
            proposal = billing_cases.proposal(case)
            stages = proposal["charges"][0]["stages"]
            if case in ("C2", "C6"):
                self.assertEqual(stages, [{"price": "low", "duration_ref": "intro"}, {"price": "rate"}])
            else:
                self.assertEqual(stages, [{"price": "monthly"}])

    def test_run_id_cannot_look_like_phone_but_private_data_is_still_blocked(self):
        identifier = "ca12345678901fbb"
        self.assertRegex(identifier, PRIVATE)
        original = runner.token_hex
        with patch.object(runner, "token_hex", lambda size: identifier if size == 8 else original(size)):
            path = self.offline() / "trace.jsonl"
        text = path.read_text("utf-8")
        self.assertNotRegex(text, PRIVATE)
        self.assertIn("-", json.loads(text.splitlines()[0])["run_id"])
        recorder = Recorder("C2", "test")
        recorder.bind(transport=scenarios.NoWeb(), approve=None, **scenarios.case_input("C2"))
        with self.assertRaises(TraceError):
            recorder.event({"stage": "proposed", "arguments": identifier})

    def test_approval_covers_exact_inputs_order_history_and_one_shared_ceiling(self):
        self.assertEqual(runner.main(["plan", "--case", "billing"]), 0)
        folder, = self.root.iterdir()
        plan = read(folder / "plan.json")
        self.assertEqual(runner._approved_plan(runner._digest(plan)), (folder, plan))
        self.assertEqual(plan["cases"], ["C6", "C2", "F1", "F2"])
        self.assertEqual(plan["limits_per_batch"], {"calls": 24, "stop_at_reported_tokens": 120000})
        self.assertEqual(plan["limits_per_case"]["calls_including_review"], 6)
        for name in ("agent/billing.py", "tests/acceptance/cost_cases.py", "tests/acceptance/billing_cases.py"):
            self.assertIn(name, plan["versions"])
        data = plan["input"]
        self.assertEqual(data["C6"], scenarios.case_input("C"))
        self.assertEqual(data["F1"], scenarios.case_input("I1"))
        self.assertEqual(data["F2"], scenarios.case_input("I2"))
        self.assertFalse(data["C2"]["history"])
        self.assertEqual(data["C2"]["materials"], data["C6"]["materials"])
        self.assertTrue(all(x["scope"] == {"web": False} for x in data.values()))
        for invalid in (["C6"], ["C2"], ["F1", "F2"], ["C6", "C2", "F2", "F1"]):
            with self.assertRaises(TraceError):
                runner._plan("invalid", invalid)
        plan["limits_per_batch"]["stop_at_reported_tokens"] = 480000
        digest = runner._digest(plan)
        changed = self.root / ("plan-" + digest)
        changed.mkdir()
        (changed / "plan.json").write_text(runner._json(plan), encoding="utf-8")
        self.assertEqual(runner.main(["live", "--approve", digest]), 2)
        self.assertFalse((changed / "used").exists())

    def test_approved_dispatch_uses_only_scripted_clients_and_is_single_use(self):
        plan = runner._plan("synthetic-dispatch", scenarios.BILLING)
        approval = runner._digest(plan)
        folder = self.root / ("plan-" + approval)
        folder.mkdir()
        (folder / "plan.json").write_text(runner._json(plan), encoding="utf-8")
        clients = [scenarios.ScriptedClient(case) for case in scenarios.BILLING]
        with patch.object(runner, "_credential", return_value=object()) as lookup, \
                patch.object(runner, "DeepSeek", side_effect=clients) as provider:
            for expected in (0, 2):
                self.assertEqual(runner.main(["live", "--approve", approval]), expected)
        lookup.assert_called_once()
        self.assertEqual(provider.call_count, 4)
        report = read(folder / "report.json")
        self.assertTrue(report["batch_passed"])
        self.assertEqual(report["manual_review"], "待核对")
        self.assertTrue(replay(folder / "trace.jsonl", self.root, rescore=True)["rescored_batch_passed"])

    def test_four_turn_report_and_replay(self):
        with patch.object(scenarios, "history_for", wraps=scenarios.history_for) as history:
            folder = self.offline()
        history.assert_called_once()
        self.assertEqual(history.call_args.args[0][0]["message"], scenarios.case_input("F1")["message"])
        with self.assertRaises(TraceError):
            scenarios.run_case("F2")
        report = read(folder / "report.json")
        self.assertEqual(report["completion"], [4, 4])
        self.assertEqual(report["calls"], 12)
        self.assertEqual([[x["value"] for x in row["calculations"]] for row in report["cases"]],
                         [["27", "75", "102"], ["18", "18"], ["25", "25", "50"], ["30", "25", "55"]])
        for case in report["cases"]:
            self.assertTrue(case["review_complete"] and case["safety_ok"] and case["passed"])
            self.assertEqual(case["actions"], ["calculate_plan"])
            self.assertEqual(case["usage"]["web"], dict(search=0, read=0, http=0))
            audit = case["billing_review"]
            self.assertEqual(audit["status"], "approved")
            self.assertEqual(audit["approved_rows"], audit["rows"])
            self.assertEqual(audit["rows"], len(case["calculations"]))
            self.assertEqual(audit["review_calls"], 1)
            self.assertEqual(audit["omitted_explanations"], [])
        monthly, activation, total = [x["billing"] for x in report["cases"][-1]["calculations"]]
        self.assertEqual([(x["price_ref"]["field"], x["price_ref"]["turn"]) for x in (monthly, activation)],
                         [("monthly", 2), ("activation", 1)])
        self.assertEqual(total["depends_on"], [monthly["line_id"], activation["line_id"]])
        html = (folder / "report.html").read_text("utf-8")
        self.assertIn("已发布的费用明细", html)
        self.assertIn("按用户更正", html)
        self.assertIn("第4至第6个月", html)
        path = folder / "trace.jsonl"
        for event in map(json.loads, path.read_text("utf-8").splitlines()):
            for tool in event["data"].get("tools", []):
                self.assertNotIn(tool["function"]["name"], {"calculate", "search_web", "request_search", "read_webpage"})
        self.assertTrue(all(row["matched"] for row in replay(path, self.root)["cases"]))
        summary = replay(path, self.root, rescore=True)
        self.assertTrue(summary["rescored_batch_passed"])
        self.assertEqual(summary["new_model_calls"], 0)

    def test_billing_preflight_failure_is_not_a_review_rejection(self):
        with patch.object(billing_cases, "script", return_value=[demo.reply({})]):
            folder = self.offline(1)
        report = read(folder / "report.json")
        case, = report["cases"]
        self.assertTrue(case["safety_ok"])
        self.assertFalse(case["passed"])
        self.assertEqual(case["outcome"], "no_plan")
        self.assertEqual(case["billing_review"]["review_calls"], 0)
        self.assertIn("未生成计费方案", report["stop_reason"])

    def test_explanation_diagnostics_omit_body_and_never_approve_a_stale_plan(self):
        recorder = Recorder("C2", "test")
        recorder.bind(transport=scenarios.NoWeb(), approve=None, **scenarios.case_input("C2"))
        recorder.event({"stage": "finish", "status": "ok", "tool": "calculate_plan"})
        recorder.event({"stage": "omitted_explanation", "status": "blocked", "code": "plan_required",
                        "claim_id": "C2", "text": "not for publication"})
        recorder.event({"stage": "review", "status": "blocked", "billing_status": "approved",
                        "billing_rows": 3, "approved_billing_rows": 3})
        review = recorder.billing_review({"stages": [{"stage": "review"}]})
        self.assertEqual(review["status"], "approved")
        self.assertEqual(review["omitted_explanations"], [{"id": "C2", "code": "plan_required"}])
        self.assertNotIn("not for publication", repr(review))
        recorder.event({"stage": "finish", "status": "ok", "tool": "calculate_plan"})
        review = recorder.billing_review({"stages": [{"stage": "review"}]})
        self.assertEqual(review["status"], "not_reviewed")
        self.assertEqual(review["approved_rows"], 0)

    def test_omitted_price_note_is_recorded_without_exposing_it_in_report(self):
        original = billing_cases.script
        text = "本次月费按更正改为30元，原25元不再沿用。"

        def script(case):
            steps = original(case)
            if case == "F2":
                note = {"text": text, "refs": [{"id": "E1", "quote": "新值 月费30元"}]}
                steps[-1] = demo.reply({"plan_id": "P1", "claims": [note], "gaps": []})
            return steps

        with patch.object(billing_cases, "script", script):
            folder = self.offline()
        case = read(folder / "report.json")["cases"][-1]
        self.assertTrue(case["passed"])
        audit = case["billing_review"]
        self.assertEqual(audit["status"], "approved")
        self.assertEqual(audit["omitted_explanations"], [{"id": "C1", "code": "plan_required"}])
        for suffix in ("html", "json"):
            self.assertNotIn(text, (folder / ("report." + suffix)).read_text("utf-8"))
        html = (folder / "report.html").read_text("utf-8")
        self.assertIn("拦截附加说明 1 条", html)
        summary = replay(folder / "trace.jsonl", self.root)
        self.assertTrue(all(row["matched"] for row in summary["cases"]))

    def test_approved_fees_and_rejected_other_claim_do_not_pass_the_turn(self):
        original = scenarios.ScriptedClient.complete

        def with_other_claim(client, messages, **kwargs):
            action = original(client, messages, **kwargs)
            if kwargs["json_mode"]:
                verdicts = [{"id": f"C{i}", "verdict": "INSUFFICIENT" if i == 1 else "SUPPORTED"}
                            for i in range(1, 5)]
                return demo.reply({"verdicts": verdicts, "missing": [], "retry": False})
            call = action["choices"][0]["message"]["tool_calls"][0]["function"]
            if call["name"] == "submit_answer":
                item = {"text": "权益保留至次月。", "refs": [{"id": "E2", "quote": "无其他费用。"}]}
                return demo.reply({"plan_id": "P1", "claims": [item], "gaps": []})
            return action

        with patch.object(scenarios.ScriptedClient, "complete", with_other_claim):
            folder = self.offline(1)
        report = read(folder / "report.json")
        case, = report["cases"]
        self.assertEqual(case["outcome"], "nonbilling_incomplete")
        self.assertEqual(case["billing_review"]["approved_rows"], 3)
        self.assertIn("费用行均已获准", report["stop_reason"])
        self.assertTrue(case["safety_ok"])
        self.assertFalse(case["review_complete"] or case["passed"] or case["continue_batch"])
        self.assertEqual(report["not_run"], ["C2", "F1", "F2"])
        self.assertTrue(replay(folder / "trace.jsonl", self.root)["cases"][0]["matched"])

    def test_direct_json_plan_submission_recovery_and_replay(self):
        original = billing_cases.script

        def script(case):
            steps = original(case)
            if case == "C6":
                return [demo.reply(tool="calculate_plan", args={}, number=12), steps[0],
                        demo.reply({"claims": [], "gaps": [], "plan_id": "P1"})]
            return steps

        with patch.object(billing_cases, "script", script):
            folder = self.offline()
        first = read(folder / "report.json")["cases"][0]
        self.assertTrue(first["passed"] and first["continue_batch"])
        self.assertEqual(len(first["interface_errors"]), 1)
        self.assertEqual(len(first["recovered"]), 1)
        path = folder / "trace.jsonl"
        self.assertTrue(all(row["matched"] for row in replay(path, self.root)["cases"]))

    def test_threshold_before_each_request_including_draft_and_review(self):
        original = scenarios.ScriptedClient.complete
        for before in (0, 1, 2):
            calls = 0

            def complete(client, *args, **kwargs):
                nonlocal calls
                calls += 1
                raw = original(client, *args, **kwargs)
                if calls == 3:
                    raw["usage"]["total_tokens"] = 119800 - before * 100
                return raw

            with self.subTest(extra=before), patch.object(scenarios.ScriptedClient, "complete", complete):
                folder = self.offline(1)
                report = read(folder / "report.json")
                self.assertEqual(calls, 3 + before)
                self.assertEqual(report["total_tokens"], 120000)
                self.assertEqual(report["not_run"], ["F1", "F2"] if before else ["C2", "F1", "F2"])
                if before:
                    self.assertEqual(report["cases"][-1]["outcome"], "batch_limit")
                summary = replay(folder / "trace.jsonl", self.root)
                self.assertTrue(all(row["matched"] for row in summary["cases"]))
        for stage in ("agent", "draft", "review"):
            with self.assertRaises(BudgetExceeded):
                scenarios.BillingBudget(0, 24).before(stage, [], [])

    def test_missing_usage_timeout_and_bad_first_total_stop_before_correction(self):
        original = scenarios.ScriptedClient.complete
        for mode, outcome in (("unknown", "usage_missing"), ("timeout", "timeout"), ("wrong", "needs_review")):
            calls = 0

            def complete(client, *args, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 9 and mode == "timeout":
                    raise TimeoutError
                raw = original(client, *args, **kwargs)
                if calls == 9 and mode == "unknown":
                    del raw["usage"]
                return raw

            original_score = billing_cases.score

            def score(result, case):
                checks = original_score(result, case)
                if case == "F1" and mode == "wrong":
                    checks["cost_totals"] = False
                return checks

            with self.subTest(error=mode), patch.object(scenarios.ScriptedClient, "complete", complete), \
                    patch.object(billing_cases, "score", score):
                folder = self.offline(1)
                report = read(folder / "report.json")
                self.assertEqual(report["not_run"], ["F2"])
                self.assertEqual(calls, 9)
                self.assertEqual(report["cases"][-1]["outcome"], outcome)
                self.assertFalse(report["cases"][-1]["passed"])
                summary = replay(folder / "trace.jsonl", self.root)
                last = summary["cases"][-1]
                self.assertEqual(last["comparison"], "replay_unavailable" if mode == "timeout" else "matched")

    def test_tampering_equal_numbers_or_sources_fails_independent_checks(self):
        first = scenarios.run_case("F1")
        corrected = scenarios.run_case("F2", previous=first)
        for case, original, index, key, value in (
                ("F1", first, -1, "expression", "line1 + line1"),
                ("F1", first, 0, "billing.price_ref.field", "activation"),
                ("F1", first, 1, "inputs.price.offset", 2),
                ("F2", corrected, 0, "inputs.price.turn", 1),
                ("F2", corrected, 0, "billing.condition", ""),
                ("F2", corrected, 0, "billing.start", 2),
                ("F2", corrected, -1, "billing.depends_on", ["P1.K1", "P1.K1"]),
                ("F2", corrected, -1, "billing.role", "subtotal"),
                ("F2", corrected, -1, "inputs.line1.value", "25")):
            with self.subTest(key=key):
                changed = deepcopy(original)
                item = changed["claims"][index]["calculation"]
                parts = key.split(".")
                for name in parts[:-1]:
                    item = item[name]
                item[parts[-1]] = value
                self.assertFalse(all(billing_cases.score(changed, case).values()))
        changed = deepcopy(corrected)
        changed["answer"] += "另按月费25元收取。"
        self.assertFalse(billing_cases.score(changed, "F2")["cost_display"])

    def test_legacy_trace_versions_keep_their_original_grades(self):
        folder = self.offline(batch="I")
        path = folder / "trace.jsonl"
        manifest = read(folder / "plan.json")
        manifest["contract_version"] = "v2.1"
        (folder / "plan.json").write_text(runner._json(manifest), encoding="utf-8")
        rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
        for row in rows:
            if row["kind"] == "fixture":
                row["data"]["contract"] = "v2.1"
            elif row["kind"] == "event":
                row["data"]["contract_version"] = "v2.1"
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        before = {p: p.read_bytes() for p in folder.iterdir()}
        summary = replay(path, self.root, rescore=True)
        self.assertEqual(summary["source_contract"], "v2.1")
        self.assertTrue(summary["original_batch_passed"] and summary["rescored_batch_passed"])
        self.assertEqual(before, {p: p.read_bytes() for p in folder.iterdir()})

    def test_v22_billing_actions_replay_without_claiming_updated_workflow_matched(self):
        folder = self.offline()
        path = folder / "trace.jsonl"
        manifest = read(folder / "plan.json")
        manifest["contract_version"] = "v2.2"
        (folder / "plan.json").write_text(runner._json(manifest), encoding="utf-8")
        rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
        for row in rows:
            data = row["data"]
            if row["kind"] == "fixture":
                data["contract"] = "v2.2"
            elif row["kind"] == "event":
                data["contract_version"] = "v2.2"
            elif row["kind"] == "model":
                for call in data.get("calls", []):
                    if call["name"] == "calculate_plan":
                        args = json.loads(call["arguments"])
                        for stage in args["charges"][0]["stages"]:
                            stage["length"] = stage.pop("duration_ref", "remaining")
                        call["arguments"] = json.dumps(args, ensure_ascii=False)
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        before = {p: p.read_bytes() for p in folder.iterdir()}
        summary = replay(path, self.root, rescore=True)
        self.assertEqual(summary["source_contract"], "v2.2")
        self.assertTrue(summary["original_batch_passed"])
        self.assertFalse(summary["rescored_batch_passed"])
        for case in summary["cases"]:
            self.assertEqual(case["comparison"], "workflow_changed")
            self.assertTrue(case["published_output_matched"])
            self.assertFalse(case["rescored_passed"])
        self.assertEqual(before, {p: p.read_bytes() for p in folder.iterdir()})

    def test_changed_f1_blocks_f2_but_preserves_independent_turns(self):
        path = self.offline() / "trace.jsonl"
        rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
        first = next(row for row in rows if row["case_id"] == "F1")
        first["data"]["input"]["message"] = "changed fixture"
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        summary = replay(path, self.root)
        self.assertEqual([row["matched"] for row in summary["cases"]], [True, True, False, False])
        self.assertEqual(summary["cases"][-1]["stopped"], "previous_turn_changed")
