"""Whole-turn plan boundaries, without API access or real account data."""
import base64
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent.budget import Budget
from agent.demo import reply
from agent.evidence import Ledger, figures
from agent.runtime import run_turn
from agent.tools import Invalid, Tools
from storage.service import Service
from tests.acceptance import billing_cases as samples, scenarios
from tests.test_interfaces_v2 import group
from tests.test_runtime_v2 import Model, claim, draft, verdict
from tests.test_service_v2 import new_preview, session_data, start_data, wait_for

OK = "SUPPORTED"
NO = "INSUFFICIENT"


def propose(args=None):
    return reply(tool="calculate_plan", args=samples.proposal("C6") if args is None else args)


def submit(*claims, key="P1", direct=False):
    args = {"plan_id": key, "claims": list(claims), "gaps": []}
    return reply(args) if direct else reply(tool="submit_answer", args=args)


def execute(client, case="C6", **kwargs):
    return run_turn(client=client, billing=True, transport=scenarios.NoWeb(),
                    **{**samples.case_input(case), **kwargs})


def amounts(result):
    return [c["calculation"]["value"] for c in result["claims"] if "calculation" in c]


class PlanRuntime(unittest.TestCase):
    def test_preflight_is_pure_and_exclusive(self):
        data = samples.case_input("C6")
        ledger = Ledger(data["message"], data["materials"], [], "normal")
        tools = Tools(ledger, {}, lambda: None, None, Budget(), scenarios.NoWeb(), lambda *_: None, billing=True)
        self.assertNotIn("calculate", tools.specs)
        with self.assertRaises(Invalid):
            tools.execute("calculate", {})
        args = samples.proposal("C6")
        tools.preflight("calculate_plan", args)
        self.assertIsNone(tools.plan)
        self.assertEqual(ledger.calculations, {})
        self.assertEqual(tools.plan_attempts, 0)
        tools.execute("calculate_plan", args)
        ledger.add("补充", "text", "尚有其他条款。", 1)
        with self.assertRaises(Invalid):
            tools.submitted_plan({"plan_id": "P1"})

    def test_no_partial_execution_in_mixed_batch(self):
        mixed = group(propose(), reply(tool="list_evidence", args={}))
        model = Model(mixed, propose(), submit(), verdict(OK, OK, OK))
        result = execute(model)
        self.assertIn("denied_mixed_plan", result["diagnostics"])
        self.assertEqual(result["actions"], ["calculate_plan"])
        self.assertEqual(amounts(result), ["27", "75", "102"])

    def test_review_sees_the_table_that_is_published(self):
        for direct in (True, False):
            client = Model(propose(), submit(direct=direct), verdict(OK, OK, OK))
            result = execute(client)
            self.assertEqual(amounts(result), ["27", "75", "102"])
            self.assertEqual(len(client.calls), 3)
            messages, opts = client.calls[-1]
            self.assertFalse(opts["tools"])
            self.assertTrue(opts["json_mode"])
            packet = json.loads(messages[-1]["content"])
            self.assertEqual([c["text"] for c in packet["candidates"]],
                             [c["text"] for c in result["claims"]])
            self.assertTrue(all(c["evidence"] for c in packet["candidates"]))
            self.assertNotIn("plan", result)
            self.assertTrue(result["review_complete"])
            self.assertIn("第4至第6个月", result["answer"])

    def test_claimed_total_cannot_reuse_a_single_price_or_forge_a_record(self):
        price = claim("首月合计25元。", "月费25元", "E2")
        for fake in (submit(key="P99", direct=True),
                     draft({**price, "calculation": "P1.K1"}),
                     draft({**price, "billing": {"role": "total"}})):
            result = execute(Model(fake), case="F1")
            self.assertFalse(result["claims"])
            self.assertFalse(result["review_complete"])
        blocked = execute(Model(draft(price), draft(price)), case="F1")
        self.assertFalse(blocked["claims"])
        self.assertNotIn("25元", blocked["answer"])
        direct = execute(Model(draft(claim("月费25元。", "月费25元", "E2")), verdict(OK)), case="F1")
        self.assertEqual(direct["answer"], "月费25元。")

    def test_direct_submission_cannot_drop_an_existing_plan(self):
        result = execute(Model(propose(), draft(claim("无其他费用。", "无其他费用。", "E2"))))
        self.assertFalse(result["review_complete"])
        self.assertFalse(amounts(result))

    def test_redundant_sourced_rates_are_not_unverified_new_amounts(self):
        args = samples.proposal("C6")
        args["refs"]["use"] = {"id": "E1", "quote": "我准备连续使用6个月", "value": "5", "unit": "months"}
        duplicate = submit(claim("起始阶段持续3个月。", "起始阶段持续3个月", "E2"),
                           claim("起始阶段每月9元。", "每月9元", "E2"),
                           claim("起始阶段之后每月25元。", "之后每月25元", "E2"),
                           claim("该方案无其他费用。", "无其他费用", "E2"))
        decision = reply({"verdicts": [{"id": key, "verdict": OK}
                                        for key in ("C1", "C4", "C5", "C6", "C7")],
                          "missing": [], "retry": False})
        model = Model(propose(args), propose(), duplicate, decision)
        result = execute(model)
        obs = json.loads(model.calls[1][0][-1]["content"])
        self.assertEqual(obs["next"], "revise_args")
        self.assertNotIn("invalid_evidence", result["diagnostics"])
        self.assertEqual(result["telemetry"]["stages"]["deduplicated_rate"], 2)
        self.assertTrue(result["review_complete"])
        self.assertTrue(all(samples.score(result, "C6").values()))
        self.assertEqual(amounts(result), ["27", "75", "102"])

    def test_repeated_amount_requires_same_origin_and_tariff_meaning(self):
        for text in ("首月应付25元。", "已扣之后每月25元。", "起始阶段之后每月24元。", "合计之后每月25元。"):
            duplicate = submit(claim(text, "之后每月25元", "E2"))
            decision = reply({"verdicts": [{"id": k, "verdict": OK} for k in ("C2", "C3", "C4")],
                              "missing": [], "retry": False})
            result = execute(Model(propose(), duplicate, decision, submit(key="bad", direct=True)))
            self.assertFalse(result["review_complete"])
            self.assertNotIn(text, result["answer"])
            self.assertIn("invalid_evidence", result["diagnostics"])

    def test_one_bad_component_or_missing_verdict_withholds_total(self):
        for decision in (verdict(OK, NO, OK), verdict(OK, "CONDITIONAL", OK),
                         verdict(OK, OK, OK, missing=["漏掉了强制收费项"])):
            client = Model(propose(), submit(), decision, submit(key="bad", direct=True))
            result = execute(client)
            self.assertFalse(result["review_complete"])
            self.assertNotIn("102元", result["answer"])
            self.assertIn("27", amounts(result))
        missing = reply({"verdicts": [{"id": "C1", "verdict": OK}, {"id": "C3", "verdict": OK}],
                         "missing": [], "retry": False})
        result = execute(Model(propose(), submit(), missing))
        self.assertEqual(amounts(result), ["27"])
        self.assertIn("review_incomplete", result["diagnostics"])

    def test_replacing_plan_cannot_restore_an_old_total(self):
        initial = samples.proposal("C6")
        initial.pop("coverage_refs")
        initial["refs"].pop("scope")
        client = Model(propose(initial), submit(), verdict(OK, OK, NO, retry=True),
                       propose(), submit(key="P2", direct=True), verdict(OK, OK, OK))
        result = execute(client)
        self.assertEqual(result["usage"]["calls"], 6)
        self.assertTrue(result["review_complete"])
        self.assertEqual(amounts(result), ["27", "75", "102"])
        self.assertTrue(all(c["calculation"]["billing"]["plan_id"] == "P2" for c in result["claims"]))
        stale = execute(Model(propose(initial), submit(), verdict(OK, OK, NO, retry=True),
                              propose(), submit(key="P1", direct=True)))
        self.assertFalse(amounts(stale))

    def test_rejected_plan_cannot_be_resubmitted_without_recalculation(self):
        result = execute(Model(propose(), submit(), verdict(OK, NO, OK, retry=True),
                               submit(direct=True), verdict(OK, OK, OK)))
        self.assertEqual(amounts(result), ["27"])
        self.assertIn("invalid_revision", result["diagnostics"])
        self.assertFalse(result["review_complete"])

    def test_cost_question_withholds_total_but_unrelated_question_does_not(self):
        for field in ("quantity", "price", "duration", "correction", "date"):
            answer = reply({"plan_id": "P1", "claims": [], "gaps": [field]})
            decision = reply({"verdicts": [{"id": key, "verdict": OK} for key in ("C1", "C2", "C3", "G1")],
                              "missing": [], "retry": False})
            result = execute(Model(propose(), answer, decision))
            self.assertEqual("102" in amounts(result), field == "date")
            self.assertTrue(result["gaps"])

    def test_timeout_in_review_does_not_publish_table(self):
        result = execute(Model(propose(), submit(), TimeoutError()))
        self.assertIn("provider_timeout", result["diagnostics"])
        self.assertTrue(result["usage"]["usage_missing"])
        self.assertFalse(result["claims"])
        self.assertNotIn("102", result["answer"])

    def test_review_failure_does_not_leak_through_approved_sibling(self):
        other = claim("无其他费用。", "无其他费用。", "E2")
        result = execute(Model(propose(), submit(other), verdict(OK, NO, OK, OK)))
        self.assertEqual(amounts(result), ["75"])
        self.assertIn("无其他费用", result["answer"])
        self.assertNotIn("102元", result["answer"])
        self.assertNotIn("补充对应条款", result["answer"])

    def test_failed_input_can_be_fixed_once(self):
        bad = deepcopy(samples.proposal("C6"))
        bad["refs"]["use"]["value"] = "2"
        fixed = execute(Model(propose(bad), propose(), submit(), verdict(OK, OK, OK)))
        self.assertIn("denied_amount_mismatch", fixed["diagnostics"])
        self.assertTrue(fixed["review_complete"])
        self.assertEqual(amounts(fixed), ["27", "75", "102"])

    def test_years_periods_and_calendar_year(self):
        self.assertEqual([f.unit for f in figures("2027年开通2年，剩余3期。")], ["", "years", "periods"])


class BillingSession(unittest.TestCase):
    def test_preview_service_roundtrip_and_rollback(self):
        data = samples.case_input("C6")
        encoded = base64.b64encode(data["materials"][0]["content"].encode()).decode()
        with tempfile.TemporaryDirectory() as tmp:
            service = Service(Path(tmp), key="local-only", billing=True)
            session = service.new()
            def preview():
                return new_preview(service, session, message=data["message"], demo=False,
                                   attachments=[{"name":"sample.txt","data":encoded}])
            stale = preview()
            self.assertTrue(stale["billing"])
            service.billing = False
            with self.assertRaises(ValueError):
                service.start(start_data(stale))
            service.billing = True
            with patch("providers.deepseek.DeepSeek.request",
                       side_effect=[propose(), submit(), verdict(OK, OK, OK)]) as mock:
                current = preview()
                self.assertFalse(mock.called)
                job = service.start(start_data(current))
                result = wait_for(service.jobs, job["job_id"])["result"]
                self.assertEqual(mock.call_count, 3)
            self.assertFalse(service.history.path.exists())
            self.assertEqual(amounts(result["turns"][0]["result"]), ["27", "75", "102"])
            saved = service.save(session_data(result))
            old = Service(Path(tmp), key="local-only", billing=False)
            self.assertEqual(old.read(saved["id"]), saved)
            follow = new_preview(old, saved, demo=False, include_history=True)
            self.assertFalse(follow["billing"])
            self.assertNotIn("billing", str(follow["history"]))
            self.assertNotIn("P1.K", str(follow["history"]))
            old.end(session_data(saved), delete=True)
            self.assertEqual(old.list()["conversations"], [])
