"""R3 end-to-end release checks with independent, scripted reviewer decisions."""
from copy import deepcopy
import json
import unittest

from agent.budget import Budget, MAX_CALLS
from agent.demo import reply
from agent.runtime_r3 import R3Turn
from tests.acceptance.scenarios import FakeClock, ScriptedTransport
from tests.test_r2_flow import DRAFT, MATERIAL, MESSAGE, PLAN


ASK = "关闭续费后，企业成员还能导出文件吗？"
RULE = "企业管理员关闭续费后仍可导出文件至本期结束。"
SCOPED = "对于企业管理员，关闭续费后本期内仍可导出文件。"
OVERBROAD = "关闭续费后，所有成员都可继续导出文件。"


def draft(*texts):
    return reply({"answers": [{
        "question": {"intent": "核对导出权限", "anchors": [{"id": "E1", "quote": ASK}]},
        "claims": [{"text": text, "refs": [{"id": "E2", "quote": RULE}]} for text in texts],
    }]})


class ReviewWire(ScriptedTransport):
    """Bind replies to the actual batch sent to the reviewer, including rechecks."""

    def __call__(self, url, body, *, timeout):
        step = super().__call__(url, body, timeout=timeout)
        if callable(step):
            return reply(step(json.loads(body["messages"][1]["content"])))
        return step


def receipt(*rows, **extra):
    return lambda packet: {"batch": packet["batch"], "review": list(rows), **extra}


def decision(key, status="supported", **details):
    return {"id": key, "status": status, **details}


def pricing(*rows, confirmed=True, fee_checks=True):
    fields = {"confirmed_changes": [1] if confirmed else []}
    if fee_checks:
        fields["fee_checks"] = [{
            "plan_id": "P1", "items": [{"line": "C1", "ref": "R2", "scope_refs": ["R3"]}],
            "excluded": [], "unresolved": [],
        }]
    return receipt(*rows, **fields)


class ReviewFixture:
    def execute(self, *steps, message=ASK, material=RULE, spare_calls=0):
        # Reserve precisely the requested path. A blocked item cannot be rescued
        # by an uncontrolled repair or a further reviewer call in these tests.
        budget = Budget(clock=FakeClock())
        for _ in range(MAX_CALLS - len(steps) - spare_calls):
            budget.before("review", [], [])
            budget.record({"usage": {"total_tokens": 10}})
        wire = ReviewWire(*steps)
        turn = R3Turn(
            client=wire.client_factory(), budget=budget, message=message, mode="normal", scope={},
            task={"task_id": "r3", "number": 1, "user_source_id": "ask", "task_revision": 0,
                  "questions": [], "facts": [], "same_subscription": True},
            materials=[{"version": 1, "source_id": "doc", "label": "示例", "kind": "text",
                        "content": material}],
            history=[], progress=lambda *args: None, guard=lambda: None, approve=None,
        )
        result = turn.run()
        self.assertEqual(len(wire.sent), len(steps), result["diagnostics"])
        for step, request in zip(steps, wire.sent):
            if callable(step):
                self.assertNotIn("tools", request)
                self.assertEqual([m["role"] for m in request["messages"]], ["system", "user"])
        return result


class ReleaseBoundaries(ReviewFixture, unittest.TestCase):
    def fees(self, review, explanation=DRAFT):
        return self.execute(reply(tool="calculate_plan", args=PLAN), reply(explanation), review,
                            message=MESSAGE, material=MATERIAL)

    def test_conditional_approval_needs_no_retyped_condition(self):
        result = self.execute(draft(SCOPED), receipt(decision("C1", "conditional")))
        self.assertEqual(result["answer"], SCOPED)
        claim, = result["claims"]
        self.assertEqual(claim["verdict"], "CONDITIONAL")
        self.assertEqual(claim["evidence"][0]["quote"], RULE)

    def test_wrong_role_with_same_source_does_not_displace_approved_sentence(self):
        review = receipt(decision("C2", "reject", reason="原件限定管理员。"), decision("C1"))
        result = self.execute(draft(SCOPED, OVERBROAD), review)
        self.assertEqual(result["answer"], SCOPED)
        self.assertEqual(result["questions"][0]["by"], ["C1"])

    def test_unreviewed_sibling_stays_out_of_answer_and_claim_graph(self):
        result = self.execute(draft(OVERBROAD, SCOPED), receipt(decision("C2")))
        self.assertFalse(result["review_complete"])
        self.assertEqual(result["answer"], SCOPED)
        self.assertEqual(result["questions"][0]["by"], ["C2"])
        self.assertEqual([n["id"] for n in result["state"]["task_delta"]["nodes"]], ["1:C2"])

    def test_dependent_follow_up_is_hidden_when_its_antecedent_is_rejected(self):
        follow_up = "这项规则仅在本期有效。"
        review = receipt(decision("C1", "reject", reason="扩大适用身份。"),
                         decision("C2", depends_on=["C1"]), decision("C3"))
        result = self.execute(draft(OVERBROAD, follow_up, SCOPED), review)
        self.assertEqual(result["answer"], SCOPED)
        self.assertEqual(result["questions"][0]["by"], ["C3"])

    def test_cyclic_review_dependencies_do_not_create_approvals(self):
        review = receipt(decision("C1", depends_on=["C2"]), decision("C2", depends_on=["C1"]))
        result = self.execute(draft(SCOPED, OVERBROAD), review)
        self.assertFalse(result["claims"])
        self.assertFalse(result["state"]["task_delta"]["nodes"])

    def test_corrupt_or_foreign_batch_cannot_grant_approval(self):
        ok = decision("C1")
        for label, review in (
            ("no batch", lambda packet: {"review": [ok]}),
            ("stale batch", receipt(ok, batch="foreign")),
            ("duplicate", receipt(ok, decision("C1", "reject", reason="身份不符。"))),
            ("unknown", receipt(ok, decision("C2"))),
            ("unknown status", receipt(decision("C1", "probably"))),
            ("unknown change", receipt(ok, confirmed_changes=[1])),
            ("unknown withdrawal", receipt(ok, confirmed_withdrawals=["Q9"])),
        ):
            with self.subTest(label=label):
                result = self.execute(draft(SCOPED), review)
                self.assertFalse(result["claims"])
                self.assertNotIn(SCOPED, result["answer"])
                self.assertFalse(result["state"]["task_delta"]["fact_changes"])

    def test_reviewer_cannot_insert_its_own_display_text(self):
        review = receipt(decision("C1", text=OVERBROAD))
        result = self.execute(draft(SCOPED), review)
        self.assertNotIn(OVERBROAD, result["answer"])
        self.assertTrue(all(c["text"] == SCOPED for c in result["claims"]))

    def test_invented_quote_never_becomes_reviewable_evidence(self):
        candidate = json.loads(draft(SCOPED, OVERBROAD)["choices"][0]["message"]["content"])
        candidate["answers"][0]["claims"][1]["refs"][0]["quote"] = "所有成员可导出。"

        def approve_all(packet):
            self.assertEqual([row["text"] for row in packet["claims"]], [SCOPED])
            return {"batch": packet["batch"], "review": [decision(c["id"]) for c in packet["claims"]]}

        result = self.execute(reply(candidate), approve_all)
        self.assertEqual(result["answer"], SCOPED)
        self.assertEqual(result["claims"][0]["evidence"][0]["quote"], RULE)

    def test_incorrect_explanation_does_not_erase_verified_amounts(self):
        answers = deepcopy(DRAFT)
        answers["answers"][0]["claims"].append({"text": "四个月总额为79元。", "uses": ["P1.K2"]})
        result = self.fees(pricing(decision("C4", "reject", reason="金额不等于所选合计。"),
                                   decision("C3"), decision("C1"), decision("C2")), answers)
        self.assertEqual([c["id"] for c in result["claims"]], ["C1", "C2", "C3"])
        self.assertIn("总额为76元", result["answer"])
        self.assertNotIn("79元", result["answer"])

    def test_model_cannot_override_unapproved_cost_dependencies(self):
        line, total, explanation = map(decision, ("C1", "C2", "C3"))

        def wrong_scope(packet):
            data = pricing(line, total, explanation)(packet)
            item, = data["fee_checks"][0]["items"]
            item["scope_refs"] = [item["ref"]]
            return data

        for label, review, visible in (
            ("unconfirmed horizon", pricing(line, total, explanation, confirmed=False), []),
            ("rejected line", pricing(decision("C1", "reject", reason="错误套餐。"),
                                      total, explanation), []),
            ("missing fee checks", pricing(line, total, explanation, fee_checks=False), ["C1"]),
            ("price substituted for fee scope", wrong_scope, ["C1"]),
            ("unreviewed total", pricing(line, explanation), ["C1"]),
        ):
            with self.subTest(label=label):
                result = self.fees(review)
                self.assertEqual([c["id"] for c in result["claims"]], visible)
                self.assertNotIn("总额为76元", result["answer"])

    def test_first_receipt_cannot_approve_a_later_revision(self):
        batches = []

        def first(packet):
            batches.append(packet["batch"])
            return {"batch": packet["batch"], "review": [
                decision("C1", "revise", reason="身份扩大。", suggestion="限定企业管理员。")]}

        def fix(packet):
            permit, = packet["issues"]
            return {"issue_id": permit["issue_id"], "base_revision": permit["base_revision"],
                    "action": "revise", "claim": {"text": SCOPED, "refs": [{"id": "R1"}]}}

        def stale(packet):
            batches.append(packet["batch"])
            return {"batch": batches[0], "review": [decision("C1")]}

        result = self.execute(draft(OVERBROAD), first, fix, stale)
        self.assertNotEqual(batches[0], batches[1])
        self.assertFalse(result["claims"])
        self.assertNotIn(SCOPED, result["answer"])
        self.assertNotIn(OVERBROAD, result["answer"])
