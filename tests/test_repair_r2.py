"""Exercise the actual release and revision boundary with scripted R2 judgments."""
from copy import deepcopy
import json
import unittest

from agent.release_r2 import publish
from agent.repair_r2 import apply, merge, offer
from agent.task_evidence import TaskLedger
from agent.budget import Budget
from agent.demo import reply
from tests.acceptance.scenarios import FakeClock, ScriptedTransport
from tests.test_release_r2 import packet
from tests.test_publication_v25 import question, released, states, support


def setup():
    ledger = TaskLedger(
        {"number": 1, "user_source_id": "u1"}, "关闭续费后收藏会怎样？",
        [{"source_id": "m1", "version": 1, "kind": "text", "label": "条款",
          "content": "仍可查看。试用用户的收藏保留 30 天。"},
         {"source_id": "m2", "version": 1, "kind": "text", "label": "其他",
          "content": "其他套餐立即清空。"}], [], "normal")
    ledger.payload({})
    ledger.bind({"id": "E2", "quote": "仍可查看"})
    ledger.bind({"id": "E2", "quote": "试用用户的收藏保留 30 天"})
    claims = [dict(id="C1", text="仍可查看。", refs=["R1"], targets=["Q1"]),
              dict(id="C2", text="试用用户的收藏保留 60 天。", refs=["R2"], targets=["Q1"])]
    frozen = dict(questions=[question(1, "关闭续费后收藏会怎样")], plans=[], gaps=[], claims=claims,
                  refs=deepcopy(ledger.refs))
    review = dict(decisions=support("C1") + [dict(id="C2", verdict="INSUFFICIENT")],
                  goals=[dict(id="Q1", status="partial")],
                  issues=[dict(code="missing_binding", affected=["C2"], sources=["R2"], next="repair")])
    return ledger, frozen, review


def revision(**kwargs):
    return dict(base_revision=1, issue_id="I1", action="revise",
                claim=dict(text="试用用户的收藏保留 30 天。", refs=[{"id": "R2"}], **kwargs))


def accepted(batch):
    return dict(decisions=support(*[row["id"] for row in batch["claims"] + batch["gaps"]]),
                goals=[dict(id="Q1", status="complete")], issues=[])


class Repairs(unittest.TestCase):
    def test_valid_edit_preserves_same_question_sibling(self):
        ledger, frozen, review = setup()
        first = publish(**frozen, review=review)
        permit = offer(frozen, first)
        self.assertNotIn("60 天", json.dumps(permit, ensure_ascii=False))
        batch = apply(frozen, permit, revision(), ledger)
        second = publish(**batch, review=accepted(batch))
        result = merge(first, second, permit)
        self.assertIs(result, second)
        self.assertEqual(released(result), ["C1", "C2"])
        self.assertEqual(states(result), ["answered"])
        self.assertIn("30 天", result["answer"])
        self.assertEqual(first["claims"][0], second["claims"][0])
        self.assertIn("60 天", frozen["claims"][1]["text"])
        with self.assertRaises(ValueError):
            apply(frozen, permit, revision(), ledger)

    def test_sibling_cannot_be_changed_or_erased_by_the_recheck(self):
        for change in ("erase", "tamper", "invalid"):
            ledger, frozen, review = setup()
            first = publish(**frozen, review=review)
            permit = offer(frozen, first)
            batch = apply(frozen, permit, revision(), ledger)
            recheck = accepted(batch)
            if change == "erase":
                recheck["decisions"].pop(0)
            elif change == "tamper":
                batch["claims"][0]["text"] = "不可查看。"
            else:
                recheck["decisions"].append(recheck["decisions"][0])
            second = publish(**batch, review=recheck)
            self.assertIs(merge(first, second, permit), first)

    def test_counterevidence_is_not_rolled_back_to_original_claim(self):
        ledger, frozen, review = setup()
        ledger.bind({"id": "E3", "quote": "其他套餐立即清空"})
        frozen["refs"] = deepcopy(ledger.refs)
        first = publish(**frozen, review=review)
        permit = offer(frozen, first)
        batch = apply(frozen, permit, revision(), ledger)
        recheck = accepted(batch)
        recheck["decisions"][0].update(verdict="CONFLICTING", opposing_refs=["R1", "R3"])
        second = publish(**batch, review=recheck)
        result = merge(first, second, permit)
        self.assertEqual(states(result), ["conflict"])
        self.assertFalse(result["claims"])

    def test_other_real_gap_does_not_prevent_local_improvement(self):
        ledger, frozen, review = setup()
        frozen["gaps"].append(dict(id="G1", targets=["Q1"], field="terms", text="请补充到期后的处理规则。"))
        review["decisions"].extend(support("G1"))
        first = publish(**frozen, review=review)
        permit = offer(frozen, first)
        batch = apply(frozen, permit, revision(), ledger)
        recheck = accepted(batch)
        recheck["goals"][0]["status"] = "partial"
        second = publish(**batch, review=recheck)
        result = merge(first, second, permit)
        self.assertIs(result, second)
        self.assertEqual(result["gaps"], first["gaps"])
        self.assertEqual(states(result), ["partial"])

    def test_unauthorized_sources_stale_slot_and_unknown_calculation_are_refused(self):
        for change in ("source", "revision", "issue", "field", "frozen", "repeat", "calc", "permission"):
            ledger, frozen, review = setup()
            first = publish(**frozen, review=review)
            permit = offer(frozen, first)
            reply = revision()
            if change == "source":
                reply["claim"]["refs"] = [{"id": "E3", "quote": "其他套餐立即清空"}]
            elif change == "revision":
                reply["base_revision"] = True
            elif change == "issue":
                reply["issue_id"] = "I2"
            elif change == "field":
                reply["claim"]["targets"] = ["Q2"]
            elif change == "frozen":
                frozen["questions"][0]["intent"] = "别的问题"
            elif change == "repeat":
                reply["claim"]["text"] = frozen["claims"][1]["text"]
            elif change == "calc":
                reply["claim"]["uses"] = ["P2.K1"]
            elif change == "permission":
                permit["sources"] = ["E3"]
            with self.subTest(change=change), self.assertRaises(ValueError):
                apply(frozen, permit, reply, ledger)

    def test_decline_is_once_only(self):
        ledger, frozen, review = setup()
        permit = offer(frozen, publish(**frozen, review=review))
        reply = dict(base_revision=1, issue_id="I1", action="decline")
        self.assertIsNone(apply(frozen, permit, reply, ledger))
        with self.assertRaises(ValueError):
            apply(frozen, permit, reply, ledger)

    def test_local_rejection_and_reviewer_omission_share_one_slot(self):
        ledger, frozen, review = setup()
        frozen["claims"].pop()
        review["decisions"].pop()
        review["issues"][0].update(code="missing_answer", affected=["Q1"])
        rejected = [dict(code="missing_binding", targets=["Q1"], affected=[], sources=[], next="repair",
                         path="claims[1].refs")]
        first = publish(**frozen, review=review, rejected=rejected)
        self.assertEqual(len(first["issues"]), 1)
        permit = offer(frozen, first)
        self.assertEqual(permit["path"], "claims[1].refs")
        batch = apply(frozen, permit, revision(), ledger)
        second = publish(**batch, review=accepted(batch))
        self.assertIs(merge(first, second, permit), second)


def run_script(steps, message, material):
    from agent.runtime_r2 import run_turn

    wire = ScriptedTransport(*steps)
    task = dict(task_id="demo", number=1, user_source_id="ask", task_revision=0,
                questions=[], facts=[], same_subscription=True)
    result = run_turn(client=wire.client_factory(), task=task, message=message,
                      materials=[dict(version=1, source_id="price", kind="text", label="原件", content=material)],
                      history=[], mode="normal", scope={}, budget=Budget(clock=FakeClock()),
                      progress=lambda *a: None, guard=lambda: None, approve=None)
    return wire.sent, result


class Runtime(unittest.TestCase):
    def test_real_protocol_rebuild_and_timeout_preserve_distinct_approvals(self):
        message, price = "连续使用4个月共多少钱？", "甲套餐每月19元。无其他费用。"
        args = dict(question=dict(intent="核算费用", anchors=[dict(id="E1", quote=message)]),
                    goal="period_cost", currency="CNY", horizon=dict(id="E1", quote="连续使用4个月"),
                    charges=[dict(kind="recurring", basis="month", price=dict(id="E2", quote="每月19元"))])
        draft = dict(answers=[dict(question=dict(id="Q1"), plan_id="P1",
                                  claims=[dict(text="四个月的月费共 76 元。", uses=["P1.K1"])])])

        def review(final):
            return reply(dict(decisions=support("C1", "C2", "C3"), confirmed_changes=[1],
                              goals=[dict(id="Q1", status="complete" if final else "partial")],
                              issues=[] if final else [dict(code="missing_binding", affected=["P1"],
                                                           sources=["E2"], next="repair")],
                              fee_checks=[dict(plan_id="P2" if final else "P1", excluded=[], unresolved=[],
                                               items=[dict(line="C1", ref="R2",
                                                           scope_refs=["R3"] if final else [])])]))

        prelude = [reply(tool="list_evidence", args={}), reply(tool="calculate_plan", args=args), reply(draft),
                   review(False), reply(dict(base_revision=1, issue_id="I1", action="bind",
                                             ref=dict(id="E2", quote="无其他费用")))]
        for success in (True, False):
            steps = prelude + [review(True) if success else TimeoutError()]
            wire, result = run_script(steps, message, price)
            self.assertEqual(len(wire), 6, result)
            self.assertTrue(all(not body.get("tools") for body in wire[3:]))
            self.assertEqual(result["repair"]["recovered"], success)
            self.assertEqual(result["claims"][1]["calculation"]["billing"]["role"],
                             "total" if success else "subtotal")
            self.assertEqual(result["claims"][2]["text"], "四个月的月费共 76 元。")
            self.assertEqual("superseded_plan" in result["state"], success)

    def test_free_text_correction_in_a_single_question(self):
        message = "关闭续费后收藏会怎样？"
        material = "同一套餐的收藏仍可查看。试用用户的收藏保留 30 天。"
        question_data = dict(intent="收藏", anchors=[dict(id="E1", quote=message)])
        claims = [dict(text="同一套餐的收藏仍可查看。", refs=[dict(id="E2", quote="同一套餐的收藏仍可查看")]),
                  dict(text="试用用户的收藏保留 60 天。", refs=[dict(id="E2", quote="试用用户的收藏保留 30 天")])]
        _, _, initial = setup()
        steps = [reply(dict(answers=[dict(question=question_data, claims=claims)])), reply(initial),
                 reply(revision()), reply(dict(decisions=support("C2", "C1"), goals=[dict(id="Q1", status="complete")],
                                               issues=[]))]
        wire, result = run_script(steps, message, material)
        self.assertEqual(len(wire), 4)
        self.assertEqual(result["status"], "complete")
        self.assertTrue(result["repair"]["recovered"])
        self.assertEqual(result["answer"], "同一套餐的收藏仍可查看。\n\n试用用户的收藏保留 30 天。")

    def test_gap_is_an_explicit_submission_not_a_new_statement(self):
        ledger, frozen, review = setup()
        frozen["claims"].pop()
        review["decisions"].pop()
        review["issues"][0].update(code="missing_answer", affected=["Q1"])
        first = publish(**frozen, review=review)
        permit = offer(frozen, first)
        reply = dict(action="gap", base_revision=1, issue_id="I1",
                     gap=dict(field="terms", text="还需哪份补充条款？"))
        batch = apply(frozen, permit, reply, ledger)
        second = publish(**batch, review=accepted(batch))
        self.assertEqual(merge(first, second, permit)["gaps"], ["还需哪份补充条款？"])
        self.assertEqual(states(second), ["partial"])


class BillingRepair(unittest.TestCase):
    def _scenario(self):
        data = packet(fees=True)
        ledger = TaskLedger({"number": 1, "user_source_id": "u1"}, "两个月的费用",
                            [{"source_id": "m1", "version": 1, "kind": "text",
                              "label": "新依据", "content": "本次仅收月费。"}], [], "normal")
        ledger.payload({})
        ledger.refs = data["refs"]
        plan = data["plans"][0]
        plan["subtotal"] = plan.pop("total")
        plan["items"][0]["scope_refs"] = []
        data["claims"][1]["calculation"]["billing"]["role"] = "subtotal"
        review = data.pop("review")
        review["issues"] = [dict(code="missing_binding", affected=["P1"], sources=["E2"], next="repair")]
        review["fee_checks"][0]["items"][0]["scope_refs"] = []
        return ledger, deepcopy(data), review

    def test_no_new_source_or_a_missing_charge_prevents_plain_rebinding(self):
        for issue in (None, "missing_charge"):
            ledger, data, review = self._scenario()
            if issue:
                review["issues"].append(dict(code=issue, affected=["P1"], sources=["R1"], next="recalculate"))
            else:
                review["issues"][0]["sources"] = []
            first = publish(**data, review=review)
            self.assertIsNone(offer(data, first))

    def test_rebuilding_only_the_empty_scope_never_changes_prices_or_related_answers(self):
        def rebuild(batch, permit, ref):
            self.assertEqual(permit["line"], "C1")
            plan = batch["plans"][0]
            plan["id"] = "P2"
            plan["total"] = plan.pop("subtotal")
            plan["items"][0]["scope_refs"] = [ref]
            for c in batch["claims"]:
                trace = c["calculation"]
                trace["id"] = trace["id"].replace("P1.", "P2.")
                trace["billing"].update(plan_id="P2", line_id=trace["id"])
                if trace["billing"]["role"] == "line":
                    trace["inputs"]["cycles"]["id"] = "P2"
                else:
                    trace["billing"].update(role="total", depends_on=["P2.K1"])
                    c["refs"].append(ref)
            if tamper:
                batch["claims"][0]["calculation"]["inputs"]["price"]["value"] = "100"
            return batch

        for tamper in (False, True):
            ledger, data, review = self._scenario()
            first = publish(**data, review=review)
            permit = offer(data, first)
            reply = dict(action="bind", base_revision=1, issue_id="I1",
                         ref={"id": "E2", "quote": "本次仅收月费"})
            if tamper:
                with self.assertRaises(ValueError):
                    apply(data, permit, reply, ledger, rebuild=rebuild)
                continue
            batch = apply(data, permit, reply, ledger, rebuild=rebuild)
            review["issues"] = []
            review["fee_checks"][0].update(plan_id="P2", items=batch["plans"][0]["items"])
            second = publish(**batch, review=review)
            self.assertIs(merge(first, second, permit), second)
            self.assertEqual(second["claims"][-1]["calculation"]["billing"]["role"], "total")

    def test_explanation_requires_use_of_a_current_approved_row(self):
        ledger, batch, review = self._scenario()
        batch["claims"].append(dict(id="C3", targets=["Q1"], text="误写为总额。",
                                    refs=["R3"], depends_on=["C2"]))
        review["issues"] = [dict(code="missing_binding", affected=["C3"], sources=["R3"], next="repair")]
        review["decisions"].append(dict(id="C3", verdict="INSUFFICIENT"))
        first = publish(**batch, review=review)
        for uses in ([], ["P2.K1"]):
            permit = offer(batch, first)
            reply = dict(action="revise", base_revision=1, issue_id="I1",
                         claim={"text": "已知小计18元。", "refs": [{"id": "R3"}], "uses": uses})
            with self.assertRaises(ValueError):
                apply(batch, permit, reply, ledger)
        permit = offer(batch, first)
        reply = dict(action="revise", base_revision=1, issue_id="I1",
                     claim={"text": "已知小计18元。", "uses": ["P1.K2"]})
        result = apply(batch, permit, reply, ledger)
        review["issues"] = []
        review["decisions"][-1]["verdict"] = "SUPPORTED"
        second = publish(**result, review=review)
        self.assertIs(merge(first, second, permit), second)
