"""D2. Run actual preflight, compiler, first review, revision and publication."""
import json
import unittest
from unittest.mock import patch

from agent.budget import Budget
from agent.demo import reply
from agent.repairs import RepairPermit
from agent.runtime_v25 import TaskTurn
from tests.acceptance.scenarios import FakeClock, ScriptedTransport
from tests.test_authorization_v25 import question, review
from tests.test_plan_repair_v25 import arguments
from tests.test_repair_authorization_v25 import FIRST, SECOND, PROMPT, repair_script


PRICE = "甲套餐每月19元。无其他费用。"
REQUEST = "我要用甲套餐，连续使用4个月。算总额。"
BIND = dict(issue_id="I1", base_revision=1, action="bind", ref="R3")


def fee_review(*, total=False, mixed=False, **fields):
    rows = [dict(id=k, verdict="SUPPORTED") for k in ("C1", "C2")]
    coverage = [dict(target="Q1", state="answered" if total else "partial", by=["C1", "C2"])]
    if mixed:
        rows.append(dict(id="C3", verdict="SUPPORTED"))
        coverage.append(dict(target="Q2", state="answered", by=["C3"]))
    scope = "R4" if mixed else "R3"
    checks = [dict(plan_id="P2", items=[dict(line="C1", ref="R2", scope_refs=[scope])],
                   excluded=[], unresolved=[])] if total else []
    return reply({**dict(decisions=rows, coverage=coverage, issues=[], fee_checks=checks), **fields})


def fee_steps(*, mixed=False):
    args = {**arguments(), "targets": ["new.1"], "new_questions": [question("算总额")]}
    draft = dict(plan_id="P1", targets=["Q1"], claims=[], gaps=[])
    if mixed:
        draft.update(targets=["Q1", "new.1"], new_questions=[question("收藏")],
                     claims=[dict(text=SECOND, targets=["new.1"], refs=[dict(id="E3", quote=SECOND)])])
    return [reply(tool="list_evidence", args={}), reply(tool="calculate_plan", args=args),
            reply(draft), fee_review(mixed=mixed), reply({**BIND, "ref": "R4" if mixed else "R3"}),
            fee_review(total=True, mixed=mixed)]


def simulate(steps, *, fee=False, text=None, extra=None, before=None):
    clock = FakeClock()
    wire = ScriptedTransport(*steps)
    task = dict(task_id="synthetic", number=1, task_revision=0, user_source_id="original",
                questions=[], facts=[], same_subscription=True)
    files = [text or (PRICE if fee else FIRST + SECOND)]
    if extra:
        files.append(extra)
    materials = [dict(source_id=f"document-{i}", version=1, kind="text", label="材料", content=body)
                 for i, body in enumerate(files, 1)]
    message = (REQUEST + ("收藏呢？" if extra else "")) if fee else PROMPT
    turn = TaskTurn(wire.client_factory(), task, message, materials, [], "normal", {},
                    Budget(clock=clock), lambda *a: None, lambda: None, None)
    if before:
        before(turn, wire, clock)
    result = turn.run()
    return turn, wire, result


def packet(wire, index):
    return json.loads(wire.sent[index]["messages"][-1]["content"])


class FeeRevisionTests(unittest.TestCase):
    def subtotal(self, result):
        self.assertIn("小计76元", result["answer"])
        self.assertNotIn("连续使用4个月合计76元", result["answer"])
        self.assertEqual([c["calculation"]["billing"]["role"] for c in result["claims"][:2]],
                         ["line", "subtotal"])
        self.assertEqual([c["calculation"]["id"] for c in result["claims"][:2]], ["P1.K1", "P1.K2"])
        self.assertEqual(result["questions"][0]["state"], "partial")
        self.assertFalse(result["repair"]["recovered"])

    def test_four_then_binding_and_fresh_review_no_seventh_call(self):
        turn, wire, result = simulate(fee_steps(mixed=True), fee=True, extra=SECOND)
        self.assertEqual(len(wire.sent), 6, result.get("repair"))
        self.assertEqual([s["stage"] for s in result["usage"]["stages"]],
                         ["agent", "agent", "agent", "review", "repair", "recheck"])
        self.assertEqual(result["usage"]["total_tokens"], 600)
        self.assertEqual(result["status"], "complete")
        self.assertIn("合计76元", result["answer"])
        self.assertNotIn("小计", result["answer"])
        self.assertEqual(result["repair"]["previous_plan"], "P1")
        self.assertEqual(result["repair"]["published_plan"], "P2")
        old, offer, new = (packet(wire, n) for n in (3, 4, 5))
        self.assertEqual(offer["issues"][0]["allowed"], ["bind", "decline"])
        self.assertEqual(offer["issues"][0]["candidates"][0]["quote"], "无其他费用")
        self.assertEqual(offer["issues"][0]["targets"], ["Q1"])
        self.assertEqual(new["revision"], 2)
        for req in wire.sent[3:]:
            self.assertFalse(req.get("tools"))
            self.assertEqual([m["role"] for m in req["messages"]], ["system", "user"])
        self.assertFalse({"issues", "decisions", "coverage", "fee_checks"} & new.keys())
        self.assertEqual(new["claims"][2], old["claims"][2])
        self.assertEqual(new["claims"][2]["text"], SECOND)
        self.assertEqual(old["questions"], new["questions"])
        self.assertEqual(turn.tools.plan["id"], "P1")
        self.assertEqual(old["plans"][0]["subtotal"], new["plans"][0]["total"])
        for prior, current in zip(old["claims"][:2], new["claims"]):
            self.assertEqual(prior["calculation"]["value"], current["calculation"]["value"])
            self.assertEqual(prior["depends_on"], current["depends_on"])
            for key in prior["refs"]:
                self.assertEqual(old["refs"][key], new["refs"][key])
        self.assertEqual(new["claims"][1]["calculation"]["billing"]["depends_on"], ["P2.K1"])
        self.assertEqual(result["state"]["task_delta"]["nodes"][1]["depends_on"], ["1:C1"])
        self.assertEqual(result["claims"][1]["evidence"][-1]["quote"], "无其他费用")
        self.assertNotIn(SECOND, str(result["repair"]))
        archive = result["state"]["superseded_plan"]
        self.assertEqual(archive["id"], "P1")
        self.assertEqual(archive["rows"][1]["role"], "subtotal")
        self.assertEqual(archive["rows"][1]["depends_on"], ["P1.K1"])
        self.assertEqual(archive["rows"][1]["replaced_by"], "P2.K2")
        self.assertEqual(archive["rows"][1]["refs"], ["R1", "R2"])
        self.assertNotIn("P1", str(result["state"]["task_delta"]))

    def test_fees_only_does_not_spend_a_call_to_resubmit_plan(self):
        steps = fee_steps()
        direct = reply(tool="calculate_plan", args={**arguments(), "output": "fees_only",
                       "targets": ["new.1"], "new_questions": [question("算总额")]})
        _, wire, result = simulate([direct, *steps[3:]], fee=True)
        self.assertEqual(len(wire.sent), 4)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(packet(wire, 1)["plans"][0]["id"], "P1")
        self.assertTrue(result["repair"]["recovered"])

    def test_preflight_error_and_recovery_share_the_six_call_limit(self):
        bad = reply(tool="calculate_plan", args={**arguments(), "targets": ["new.1"],
                    "new_questions": [question("算总额")], "amount": "76"})
        _, wire, result = simulate([bad, *fee_steps()[1:]], fee=True)
        self.assertEqual(result["actions"], ["calculate_plan"])
        self.assertEqual(result["status"], "complete")
        self.assertEqual(len(wire.sent), 6)
        self.assertIn("denied_field_not_allowed", result["diagnostics"])
        stats = result["telemetry"]["tools"]["calculate_plan"]
        self.assertEqual((stats["errors"], stats["subsequent_success"]), (1, True))
        self.assertEqual(len(result["state"]["task_delta"]["questions"]), 1)

    def test_repeated_bad_plan_cannot_use_final_draft_for_a_third_plan_attempt(self):
        case = {**arguments(), "targets": ["new.1"], "new_questions": [question("算总额")]}
        bad = reply(tool="calculate_plan", args={**case, "amount": "76"})
        _, wire, result = simulate([bad, bad, reply({**case, "output": "fees_only"}), *fee_steps()[3:]], fee=True)
        self.assertFalse(result["actions"])
        self.assertFalse(result["claims"])
        self.assertEqual(len(wire.sent), 3)
        self.assertFalse(wire.sent[2].get("tools"))
        self.assertEqual(result["diagnostics"].count("denied_field_not_allowed"), 2)

    def test_estimating_review_does_not_attribute_unread_ranges_to_investigation(self):
        def inspect(turn, wire, clock):
            source = turn.ledger.records["E2"]
            self.assertEqual(source["read_ranges"], [[0, 4000]])
            estimate = json.loads(turn.review_reserve()[1]["content"])
            self.assertEqual(len(estimate["documents"][1]["text"]), 10000)
            self.assertEqual(source["read_ranges"], [[0, 4000]])

        _, _, result = simulate(repair_script(), text=FIRST + SECOND + "甲" * 12000, before=inspect)
        self.assertEqual(result["status"], "complete")

    def test_decline_misplaced_ref_or_altered_plan_cannot_publish(self):
        for answer, code in [
                (dict(issue_id="I1", base_revision=1, action="decline"), "declined"),
                ({**BIND, "ref": "R2"}, "repair_invalid"),
                ({**BIND, "plan_id": "P2"}, "repair_invalid"),
                ({**BIND, "path": "charges[0].price"}, "repair_invalid"),
                ({**BIND, "stage": 1}, "repair_invalid"),
                ({**BIND, "action": "revise"}, "repair_invalid")]:
            with self.subTest(answer=answer):
                _, wire, result = simulate([*fee_steps()[:4], reply(answer)], fee=True)
                self.subtotal(result)
                self.assertEqual(result["repair"]["outcome"], code)
                self.assertEqual(len(wire.sent), 5)

    def test_other_plan_or_external_evidence_not_a_binding(self):
        for text in ("甲套餐每月19元。乙套餐无其他费用。", "甲套餐每月19元。"):
            with self.subTest(text=text):
                _, wire, result = simulate(fee_steps()[:4], text=text, fee=True)
                self.subtotal(result)
                self.assertEqual(len(wire.sent), 4)
                self.assertEqual(result["repair"]["outcome"], "unavailable")

    def test_wrong_or_missing_second_judgment_keeps_only_approved_subtotal(self):
        for final in (fee_review(), fee_review(total=True, decisions=[]),
                      fee_review(total=True, fee_checks=[dict(plan_id="P1", items=[], excluded=[], unresolved=[])]),
                      reply({"claims": []}), TimeoutError()):
            with self.subTest(final=final):
                _, wire, result = simulate([*fee_steps()[:5], final], fee=True)
                self.subtotal(result)
                self.assertEqual(len(wire.sent), 6)
                self.assertTrue(result["repair"]["outcome"].startswith("recheck_"))
                self.assertEqual(result["repair"]["published_revision"], 1)

    def test_only_one_call_remains_after_first_review(self):
        steps = fee_steps()
        steps.insert(1, reply(tool="read_document", args={"id": "E2"}))
        _, wire, result = simulate(steps[:5], fee=True)
        self.subtotal(result)
        self.assertEqual(len(wire.sent), 5)
        self.assertEqual(result["repair"]["reason"], "call_limit")
        self.assertFalse(result["repair"]["attempted"])

    def test_no_investigation_slot_left_draft_then_review(self):
        steps = fee_steps()
        steps[1:1] = [reply(tool="read_evidence", args={"id": key}) for key in ("E1", "E2")]
        _, wire, result = simulate(steps[:6], fee=True)
        self.subtotal(result)
        self.assertEqual(len(wire.sent), 6)
        self.assertFalse(wire.sent[4].get("tools"))
        self.assertEqual([s["stage"] for s in result["usage"]["stages"][-2:]], ["draft", "review"])

    def test_final_draft_can_compile_a_local_fee_proposal_but_cannot_investigate(self):
        read = [reply(tool="read_evidence", args={"id": key}) for key in ("E1", "E2")]
        direct = {**arguments(), "output": "fees_only", "targets": ["new.1"],
                  "new_questions": [question("算总额")]}
        steps = [reply(tool="list_evidence", args={}), *read,
                 reply(tool="read_document", args={"id": "E2", "offset": 3})]
        _, wire, result = simulate([*steps, reply(direct), fee_review()], fee=True)
        self.assertEqual(len(wire.sent), 6)
        self.subtotal(result)
        self.assertEqual(result["actions"][-1], "calculate_plan")
        self.assertFalse(wire.sent[4].get("tools"))
        self.assertEqual(packet(wire, 5)["plans"][0]["id"], "P1")
        for patch_data in ({"output": "draft"}, {"amount": "76"}, {"new_questions": [
                question("算总额"), question("甲套餐")]}):
            _, wire, result = simulate([*steps, reply({**direct, **patch_data})], fee=True)
            self.assertEqual(len(wire.sent), 5)
            self.assertNotIn("calculate_plan", result["actions"])
            self.assertFalse(result["claims"])

    def test_elapsed_time_or_tokens_stop_before_repair(self):
        def delay(turn, wire, clock):
            turn.progress = lambda stage, *a: clock.advance(160) if stage == "review" else None

        for hook, reason in [(delay, "deadline"), (None, "token_limit")]:
            steps = fee_steps()[:4]
            if not hook:
                steps[3]["usage"]["total_tokens"] = 119700
            _, wire, result = simulate(steps, fee=True, before=hook)
            self.subtotal(result)
            self.assertEqual(result["repair"]["reason"], reason)
            self.assertEqual(len(wire.sent), 4)

    def test_cost_or_missing_usage_after_binding_no_automatic_retry(self):
        for count, reason in [(None, "usage_missing"), (119600, "token_limit"), (119590, "insufficient_tokens")]:
            steps = fee_steps()[:5]
            steps[-1]["usage"]["total_tokens"] = count
            _, wire, result = simulate(steps, fee=True)
            self.subtotal(result)
            self.assertEqual(len(wire.sent), 5)
            self.assertEqual(result["repair"]["reason"], reason)

    def test_unknown_usage_in_initial_review_stops_at_four(self):
        steps = fee_steps()[:4]
        del steps[-1]["usage"]
        _, wire, result = simulate(steps, fee=True)
        self.assertEqual(len(wire.sent), 4)
        self.assertTrue(result["usage"]["usage_missing"])
        self.assertEqual(result["claims"], [])
        self.assertIn("budget_stop", result["diagnostics"])

    def test_explicit_scope_issue_not_duplicated_and_sources_do_not_expand(self):
        for affected, source, count in [("P1", "E2", 6), ("P1.K2", "E2", 6), ("P1", "E1", 4)]:
            steps = fee_steps()
            issue = dict(code="missing_binding", targets=["Q1"], affected=[affected], sources=[source], next="repair")
            steps[3] = fee_review(issues=[issue])
            _, wire, result = simulate(steps, fee=True)
            self.assertEqual(len(wire.sent), count)
            if count == 6:
                self.assertEqual(result["status"], "complete")
                self.assertEqual(packet(wire, 4)["issues"][0]["sources"], ["E2"])
            else:
                self.subtotal(result)
                self.assertEqual(len(result["issues"]), 1)

    def test_unresolved_fee_or_incomplete_first_check_cannot_be_repaired_by_scope(self):
        check = dict(plan_id="P1", items=[dict(line="C1", ref="R2", scope_refs=[])], excluded=[], unresolved=[])
        for change in [dict(unresolved=["charge"]), dict(excluded=["R2"]), dict(items=[]),
                       dict(items=[dict(line=None, ref="R2", scope_refs=[])]),
                       dict(items=[dict(line="C1", ref="R1", scope_refs=[])])]:
            with self.subTest(change=change):
                steps = fee_steps()
                steps[3] = fee_review(fee_checks=[{**check, **change}])
                _, wire, result = simulate(steps, fee=True)
                self.subtotal(result)
                self.assertEqual(len(wire.sent), 4)

    def test_unrelated_same_question_claim_cannot_change_in_recheck(self):
        steps = fee_steps()
        data = dict(targets=["Q1"], gaps=[], plan_id="P1",
                    claims=[dict(targets=["Q1"], text="每月19元", refs=[dict(id="E2", quote="每月19元")])])
        steps[2] = reply(data)
        for index in (3, 5):
            original = json.loads(steps[index]["choices"][0]["message"]["content"])
            decision = (dict(id="C3", verdict="SUPPORTED") if index == 3 else
                        dict(id="C3", verdict="CONDITIONAL", condition="每月"))
            original["decisions"].append(decision)
            original["coverage"][0]["by"].append("C3")
            steps[index] = reply(original)
        _, wire, result = simulate(steps, fee=True)
        self.assertEqual(len(wire.sent), 6)
        self.subtotal(result)
        self.assertEqual(result["claims"][2]["verdict"], "SUPPORTED")
        self.assertEqual(result["repair"]["outcome"], "recheck_rejected")


class AnswerRevisionTests(unittest.TestCase):
    def first_only(self, result):
        self.assertEqual(result["answer"], FIRST)
        self.assertFalse(result["repair"]["recovered"])
        self.assertEqual(result["questions"][0]["state"], "answered")
        self.assertEqual(result["questions"][1]["by"], [])
        self.assertEqual(len(result["state"]["task_delta"]["nodes"]), 1)

    def test_repair_and_recheck_only_the_missing_answer_changes(self):
        _, wire, result = simulate(repair_script())
        first, repair, second = (packet(wire, n) for n in (1, 2, 3))
        self.assertEqual(repair["issues"][0]["allowed"], ["revise", "gap", "decline"])
        self.assertEqual(result["answer"], FIRST + "\n\n" + SECOND)
        self.assertEqual(result["repair"]["outcome"], "recovered")
        self.assertEqual(first["claims"][0], second["claims"][0])
        self.assertEqual(first["questions"], second["questions"])
        self.assertEqual(first["refs"]["R1"], second["refs"]["R1"])
        self.assertEqual(second["refs"]["R2"]["quote"], SECOND)
        self.assertEqual(second["claims"][1]["targets"], ["Q2"])
        self.assertEqual(result["issues"], [])

    def test_missed_user_goal_is_registered_before_repair(self):
        draft = dict(new_questions=[question("权益")], targets=["new.1"], gaps=[],
                     claims=[dict(targets=["new.1"], text=FIRST, refs=[dict(id="E2", quote=FIRST)])])
        issue = dict(code="unmapped_goal", targets=[], affected=["E1"], anchors=[dict(id="E1", quote="收藏")],
                     intent="随意推断不得出现在界面", next="repair", sources=["E2"])
        steps = [reply(draft), review(issues=[issue]), *repair_script()[2:]]
        _, wire, result = simulate(steps)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(packet(wire, 2)["issues"][0]["targets"], ["Q2"])
        self.assertEqual(result["questions"][1]["intent"], "收藏")
        self.assertNotIn(issue["intent"], str(result))

    def test_gap_is_independently_verified_and_uses_only_server_owned_prompt(self):
        steps = repair_script()
        steps[2] = reply(dict(issue_id="I1", base_revision=1, action="gap", field="terms"))
        steps[3] = review(decisions=[dict(id=key, verdict="SUPPORTED") for key in ("C1", "G1")],
                          coverage=[dict(target="Q1", state="answered", by=["C1"]),
                                    dict(target="Q2", state="waiting", by=["G1"])])
        _, wire, result = simulate(steps, text=FIRST)
        self.assertEqual(len(wire.sent), 4)
        self.assertEqual(result["repair"]["outcome"], "gap")
        self.assertEqual(result["questions"][1]["state"], "waiting")
        self.assertEqual(result["gap_items"][0]["field"], "terms")
        self.assertNotIn(SECOND, result["answer"])

    def test_directed_repair_refuses_other_targets_and_no_progress(self):
        base = dict(issue_id="I1", base_revision=1, action="revise",
                    claim=dict(text=SECOND, refs=[dict(id="E2", quote=SECOND)]))
        for edit in [dict(issue_id="I2"), dict(base_revision=True), dict(base_revision=0),
                     dict(targets=["Q1"]), dict(path="claims[0]"), dict(action="bind"),
                     dict(claim={**base["claim"], "targets": ["Q1"]}),
                     dict(claim=dict(text="合计99元", refs=[dict(id="E2", quote=SECOND)])),
                     dict(claim=dict(text=FIRST, refs=[dict(id="E2", quote=FIRST)])),
                     dict(claim=dict(text=SECOND, refs=[dict(id="E2", quote="未授权")])),
                     dict(action="gap", field="内部指令")]:
            with self.subTest(edit=edit):
                _, wire, result = simulate([*repair_script()[:2], reply({**base, **edit})])
                self.assertEqual(len(wire.sent), 3)
                self.first_only(result)
                self.assertEqual(result["repair"]["outcome"], "repair_invalid")

    def test_reused_or_stale_permit_is_rejected(self):
        apply = RepairPermit.apply
        for change in ("task_id", "task_revision", "content", "ref", "version", "reuse"):
            def intercept(permit, turn, response):
                if change in ("task_id", "task_revision"):
                    value = "changed" if change == "task_id" else 2
                    target = patch.dict(turn.task, {change: value})
                elif change == "ref":
                    target = patch.dict(turn.ledger.refs["R1"], quote="changed")
                elif change == "reuse":
                    apply(permit, turn, response)
                    return apply(permit, turn, response)
                else:
                    target = patch.dict(turn.ledger.records["E2"], {change: "changed"})
                with target:
                    return apply(permit, turn, response)

            with self.subTest(change=change), patch.object(RepairPermit, "apply", intercept):
                _, wire, result = simulate(repair_script())
                self.assertEqual(len(wire.sent), 3)
                self.first_only(result)

    def test_missing_external_material_cannot_grant_repair_or_search(self):
        issue = dict(code="missing_source", targets=["Q2"], affected=["Q2"], sources=["E2"], next="repair")
        _, wire, result = simulate([repair_script()[0], review(issues=[issue])])
        self.assertEqual(len(wire.sent), 2)
        self.first_only(result)
        self.assertFalse(result["repair"]["attempted"])

    def test_decline_tool_call_failure_and_invalid_recheck_do_not_publish_new_claim(self):
        for last, reason in [([reply(dict(issue_id="I1", base_revision=1, action="decline"))], "declined"),
                             ([reply(tool="search_web", args={})], "repair_invalid"),
                             ([TimeoutError()], "repair_transport_error"),
                             ([repair_script()[2], TimeoutError()], "recheck_transport_error"),
                             ([repair_script()[2], review()], "recheck_rejected"),
                             ([repair_script()[2], repair_script()[1]], "recheck_rejected")]:
            with self.subTest(reason=reason):
                _, wire, result = simulate([*repair_script()[:2], *last])
                self.first_only(result)
                self.assertEqual(len(wire.sent), 2 + len(last))
                self.assertEqual(result["repair"]["outcome"], reason)
                if reason != "declined":
                    self.assertEqual(result["execution"], "stopped")
