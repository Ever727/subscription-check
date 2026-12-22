"""D2 single-stage coverage binding against actual P/K compiler records."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from agent.actions_v25 import TaskTools
from agent.budget import Budget
from agent.evidence import EvidenceError
from agent.plan_repair import coverage_candidates, rebuild_coverage
from agent.publication import adapt_plan
from agent.task_evidence import TaskLedger


def arguments():
    return dict(goal="period_cost", currency="CNY", horizon="h",
                refs={"h": dict(id="E1", quote="连续使用4个月"),
                      "rate": dict(id="E2", quote="每月19元")},
                charges=[dict(kind="recurring", basis="month", stages=[dict(price="rate")])])


def compiled(text="甲套餐每月19元。无其他费用。", *, args=None, extra=(), **fields):
    task = dict(task_id="t1", task_revision=1, number=1, user_source_id="u1", questions=[], facts=[])
    material = dict(source_id="m1", version=4, kind="text", label="条款", content=text, page=2)
    ledger = TaskLedger(task, "我要用甲套餐，连续使用4个月。算总额。",
                        [{**material, **fields}, *extra], [], "normal")
    tools = TaskTools(ledger, task, {}, lambda: None, None, Budget(), None, lambda *a: None)
    tools.task.plan_targets = ["Q1"]
    tools.execute("calculate_plan", args if args is not None else arguments())
    for item in tools.plan["items"]:
        for cite in item["evidence"]:
            ledger.bind(cite)
    return tools


class CoverageRepairTests(unittest.TestCase):
    def test_recompile_only_empty_scope_and_preserve_original_plan(self):
        args = arguments()
        tools = compiled(args=args)
        original = deepcopy(tools.plan)
        args["refs"]["rate"]["quote"] = "每月99元"
        tools.plan_args["charges"].clear()
        self.assertEqual(tools.plan_args, arguments())
        self.assertEqual(coverage_candidates(tools, ["E2"]), [
            dict(ref="R3", source="E2", quote="无其他费用", section="甲套餐每月19元。无其他费用。")])
        self.assertEqual(coverage_candidates(tools, ["R3"]), coverage_candidates(tools))
        tools.ledger.excerpt("E2")
        with patch.object(tools, "_build_plan", wraps=tools._build_plan) as compile_plan:
            repaired = rebuild_coverage(tools, "R3")
        compile_plan.assert_called_once()
        self.assertEqual(tools.plan, original)
        self.assertEqual(tools.plan_args, arguments())
        self.assertEqual(tools.scope_refs, [])
        self.assertEqual(tools.plan_attempts, 1)
        claims, descriptor = adapt_plan(repaired, targets=["Q1"], refs=tools.ledger.refs, scope_refs=["R3"])
        self.assertEqual(descriptor, dict(id="P2", targets=["Q1"], total="C2",
                                         items=[dict(line="C1", ref="R2", scope_refs=["R3"])]))
        self.assertEqual(claims[1]["depends_on"], ["C1"])
        self.assertEqual(claims[1]["refs"], ["R1", "R2", "R3"])
        line, total = [r["calculation"] for r in claims]
        self.assertEqual((line["id"], total["id"], total["value"]), ("P2.K1", "P2.K2", "76"))
        self.assertEqual(total["billing"]["depends_on"], ["P2.K1"])
        self.assertEqual(total["inputs"]["line1"]["id"], "P2.K1")
        self.assertEqual(original["items"][1]["calculation"]["billing"]["role"], "subtotal")
        repaired["items"][0]["calculation"]["inputs"]["price"]["value"] = "0"
        self.assertEqual(tools.plan, original)

    def test_normalized_single_rate_and_key_collision(self):
        args = arguments()
        args["charges"] = [dict(kind="recurring", basis="month", price="scope1")]
        args["refs"]["scope1"] = args["refs"].pop("rate")
        tools = compiled("甲套餐每月19元，没有任何其他的收费。", args=args)
        ref = coverage_candidates(tools)[0]["ref"]
        self.assertEqual(rebuild_coverage(tools, ref)["items"][0]["calculation"]["billing"]["price_key"],
                         "scope1")

    def test_no_cross_document_or_other_bound_ref(self):
        extra = dict(source_id="m2", version=4, kind="text", label="条款", content="无其他费用。", page=3)
        tools = compiled(extra=[extra])
        foreign = tools.ledger.bind(dict(id="E3", quote="无其他费用"))
        for key in ("E3", "R2", foreign, "R999"):
            self.assertEqual(coverage_candidates(tools, [key]), [])
            with self.assertRaises(EvidenceError):
                rebuild_coverage(tools, key)
        self.assertEqual(list(tools.ledger.refs), ["R1", "R2", foreign])
        tools = compiled("甲套餐每月19元。", extra=[extra])
        self.assertEqual(coverage_candidates(tools, ["E3"]), [])

    def test_uncertain_or_non_adjacent_declaration(self):
        for text in ("甲套餐每月19元。乙套餐无其他费用。", "甲套餐每月19元。\n甲套餐无其他费用。",
                     "甲套餐每月19元。无其他费用。乙套餐每月29元。", "甲套餐每月19元。无其他费用。无其他费用。",
                     "甲套餐每月19元。首月无其他费用。", "甲套餐每月19元。之后每月23元。无其他费用。",
                     "甲套餐每月19元。无其他费用，税费另收。", "甲套餐每月19元。无其他费用吗？",
                     "甲套餐每月19元。并非无其他费用。", "甲套餐每月19元。费用尚待确认。"):
            with self.subTest(text=text):
                tools = compiled(text)
                self.assertEqual(coverage_candidates(tools), [])
                self.assertEqual(len(tools.ledger.refs), 2)
        self.assertEqual(coverage_candidates(compiled(truncated=True)), [])

    def test_missing_or_occupied_slot_and_stage_outside_horizon(self):
        args = arguments()
        args["gaps"] = ["price"]
        self.assertEqual(coverage_candidates(compiled(args=args)), [])
        args = arguments()
        args["coverage_refs"] = ["h"]
        self.assertEqual(coverage_candidates(compiled(args=args)), [])
        args = arguments()
        args["refs"].update(term=dict(id="E2", quote="前4个月"), base=dict(id="E2", quote="每月29元"))
        args["charges"][0]["stages"] = [dict(price="rate", duration_ref="term"), dict(price="base")]
        tools = compiled("前4个月每月19元。无其他费用。之后每月29元。", args=args)
        self.assertEqual(len(tools.plan["items"]), 2)
        self.assertEqual(coverage_candidates(tools), [])

    def test_prior_plan_rejection_and_expired_revision(self):
        tools = compiled()
        key = coverage_candidates(tools)[0]["ref"]
        tools.rejected_plan_id = "P1"
        self.assertEqual(coverage_candidates(tools), [])
        with self.assertRaises(EvidenceError):
            rebuild_coverage(tools, key)
        replacement = arguments()
        replacement["output"] = "fees_only"
        tools.execute("calculate_plan", replacement)
        self.assertEqual(tools.plan_args, replacement)
        self.assertEqual(tools.plan["id"], "P2")
        with self.assertRaises(EvidenceError):
            rebuild_coverage(tools, key)

    def test_dependency_and_location_rechecked_before_rebuild(self):
        for mutate in (lambda t: t.task.task.update(task_revision=2),
                       lambda t: t.task.task.update(task_id="t2"),
                       lambda t: t.task.plan_targets.append("Q2"),
                       lambda t: t.task.withdrawals.append(dict(target="Q1")),
                       lambda t: t.scope_refs.append("R1"),
                       lambda t: t.plan["items"][0]["calculation"].update(value="75"),
                       lambda t: t.ledger.records["E2"].update(page=1),
                       lambda t: t.ledger.records["E1"].update(version=2),
                       lambda t: t.ledger.records["E2"].update(content="甲套餐每月19元。另付运费。"),
                       lambda t: t.ledger.by_source.pop(("m1", 4)),
                       lambda t: t.ledger.records.pop("E2"),
                       lambda t: t.ledger.refs.pop("R1"),
                       lambda t: t.ledger.refs["R2"].update(version=5),
                       lambda t: t.ledger.refs["R3"].update(version=5),
                       lambda t: t.ledger.refs["R3"].update(offset=0),
                       lambda t: t.ledger.refs["R3"].update(page=3)):
            with self.subTest(line=mutate.__code__.co_firstlineno):
                tools = compiled()
                key = coverage_candidates(tools)[0]["ref"]
                mutate(tools)
                with self.assertRaises(EvidenceError):
                    rebuild_coverage(tools, key)

    def test_reject_rewritten_plan_numbers_dependencies_and_basis(self):
        tools = compiled()
        key = coverage_candidates(tools)[0]["ref"]
        for mutate in (lambda line, total: total.update(value="77"),
                       lambda line, total: line.update(currency="EUR"),
                       lambda line, total: line["billing"].update(quantity="1个月"),
                       lambda line, total: total["billing"].update(depends_on=["P1.K1"]),
                       lambda line, total: total["inputs"]["line1"].update(id="P1.K1")):
            with self.subTest(line=mutate.__code__.co_firstlineno):
                changed = rebuild_coverage(tools, key)
                mutate(*(item["calculation"] for item in changed["items"]))
                with patch.object(tools, "_build_plan", return_value=changed), self.assertRaises(EvidenceError):
                    rebuild_coverage(tools, key)
