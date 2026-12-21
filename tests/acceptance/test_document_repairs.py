"""Public synthetic cases for partial document repairs. No model service is used."""
import json
import unittest
from unittest.mock import Mock

from agent.budget import Budget
from agent.demo import reply
from agent.runtime import Turn
from agent.tools import QUESTIONS
from analysis_jobs import Cancelled
from providers.deepseek import DeepSeek, create_connection
from storage.history import restore, snapshot
from . import evidence_cases as g, scenarios
from .runner import _case_row
from .trace import Playback, Recorder, normalize_data


def response(ids, *, reject=None, missing=(), retry=False):
    rows = [{"id": key, "verdict": "SUPPORTED"} for key in ids]
    if reject:
        for row in rows:
            if row["id"] in reject:
                row.update(reject[row["id"]])
    return reply({"verdicts": rows, "missing": list(missing), "retry": retry})


def proposal():
    first = json.loads(g.script("G")[0]["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
    first["claims"].extend([
        {"text": "两份条款均未列出具体到期日。", "refs": [
            {"id": "E1", "quote": "请核对两份规则"}, {"id": "E2", "quote": g.CAPACITY}]},
        {"text": "哪一份协议生效尚不清楚，保守起见按更长的提前期（48 小时）操作。",
         "refs": [{"id": "E2", "quote": g.CUTOFF.format(24)}, {"id": "E3", "quote": g.CUTOFF.format(48)}]},
    ])
    first["gaps"] = ["agreement_version", "date"]
    return first


def initial_review():
    return response(["C1", "C2", "C4", "G1", "G2"],
                    reject={"C4": {"verdict": "INSUFFICIENT", "need": "agreement_version"}}, retry=True)


def fixes():
    return [{"target": "r1.C4", "gap": "agreement_version"}, {"target": "r1.C3", "gap": "date"}]


def full_refs():
    return [{"id": f"E{i}", "quote": m["content"]}
            for i, m in enumerate(g.case_input("G")["materials"], 2)]


def with_citation():
    return [fixes()[0], {"target": "r1.C3", "claim": {"text": "两份条款均未列出具体到期日。", "refs": full_refs()}}]


def payload(call):
    return json.loads(call.args[0][-1]["content"])


class DocumentRepairTests(unittest.TestCase):
    def client(self, edits, review, *, prefix=(), initial=None):
        model = Mock()
        model.complete.side_effect = [*prefix, reply(initial or proposal()), initial_review(),
                                      reply({"repairs": edits}), review]
        return model

    def test_real_adapter_separates_the_draft_and_both_reviews_without_http(self):
        submission = reply(tool="submit_answer", args=proposal(), number=1)
        submission["choices"][0]["message"]["reasoning_content"] = "private-draft-sentinel"
        script = iter([submission, initial_review(), reply({"repairs": fixes()}),
                       response(["C1", "C2", "G1", "G2"])])
        sent = []

        def local_transport(url, body, timeout):
            sent.append(body)
            return next(script)

        adapter = DeepSeek(create_connection("synthetic-transport-only"), transport=local_transport)
        result = scenarios.run_case("G", client=adapter)
        self.assertTrue(all(result["checks"].values()), result["checks"])
        self.assertEqual(len(sent), 4)
        self.assertIn("tools", sent[0])
        self.assertIn("private-draft-sentinel", json.dumps(sent[2]))
        self.assertNotIn("private-draft-sentinel", json.dumps([sent[1], sent[3], result]))
        for body in sent[1:]:
            self.assertNotIn("tools", body)
            self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual([m["role"] for m in sent[2]["messages"]][-3:], ["assistant", "tool", "user"])
        self.assertEqual([m["role"] for m in sent[3]["messages"]], ["system", "user"])

    def test_six_call_repair_reuses_only_authorized_evidence_and_replays(self):
        recorder = Recorder("G", "repair")
        model = self.client(fixes(), response(["C1", "C2", "G1", "G2"]), prefix=[
            reply(tool="list_evidence", args={}, number=1),
            reply(tool="read_evidence", args={"id": "E2"}, number=2)])
        result = scenarios.run_case("G", client=model, recorder=recorder)
        recorder.finish(result)
        self.assertTrue(all(result["checks"].values()), result["checks"])
        self.assertTrue(result["review_complete"])
        self.assertEqual([s["stage"] for s in result["usage"]["stages"]],
                         ["agent", "agent", "agent", "review", "draft", "review"])
        draft, audit = model.complete.call_args_list[-2:]
        self.assertTrue(draft.kwargs["json_mode"])
        self.assertEqual(draft.kwargs["tools"], [])
        detail = payload(draft)
        self.assertEqual({p["target"] for p in detail["problems"]}, {"r1.C3", "r1.C4"})
        problem = next(p for p in detail["problems"] if p["target"] == "r1.C3")
        self.assertEqual((problem["required_documents"], problem["actual_documents"], problem["document_ids"]),
                         (2, 1, ["E2"]))
        self.assertEqual(detail["ledger_version"], 3)
        self.assertEqual([c["claim_ref"] for c in payload(audit)["candidates"]],
                         ["r1.C1", "r1.C2", "r1.G1", "r1.G2"])
        self.assertEqual(result["gaps"], [QUESTIONS["agreement_version"], QUESTIONS["date"]])
        self.assertEqual([c["text"] for c in result["claims"]], [c["text"] for c in proposal()["claims"][:2]])
        self.assertNotIn("保守", result["answer"])
        self.assertNotIn("repairs", json.dumps(result, ensure_ascii=False))
        saved = snapshot({"revision":1, "turns": [dict(**scenarios.case_input("G"), result=result, model="mock", number=1)]})
        reopened = restore("demo", saved)["turns"][0]["result"]
        self.assertEqual(result, reopened)
        self.assertEqual(result["answer"], _case_row("G", reopened)["answer"])
        playback = Playback(recorder.rows)
        duplicate = Recorder("G", "replay")
        duplicate.finish(scenarios.run_case("G", client=playback, recorder=duplicate,
                          budget=Budget(clock=lambda: playback.now, estimate=playback.estimate)))
        self.assertEqual(normalize_data(recorder.rows), normalize_data(duplicate.rows))

    def test_claim_replacement_is_bound_to_its_original_slot_and_rechecked(self):
        edits = with_citation()
        model = self.client(edits, response(["C1", "C2", "C3", "G1", "G2"]))
        result = scenarios.run_case("G", client=model)
        self.assertTrue(result["review_complete"], result["diagnostics"])
        self.assertEqual([c["claim_ref"] for c in result["claims"]], ["r1.C1", "r1.C2", "r2.C3"])
        self.assertEqual([r["id"] for r in result["claims"][2]["evidence"]], ["E2", "E3"])
        self.assertEqual(result["answer"].count(edits[1]["claim"]["text"]), 1)
        self.assertIn("r1.C3", json.dumps(payload(model.complete.call_args)))
        self.assertEqual(model.complete.call_args.kwargs["tools"], [])

    def test_bad_target_schema_or_citation_never_replaces_approved_siblings(self):
        f = fixes()
        wrong = with_citation()
        wrong[1]["claim"]["refs"].pop()
        replacement = with_citation()[1]["claim"]
        for value in ([], f[:1], [f[1], f[1]], [f[0], dict(f[1], target="r1.C1")],
                      [f[0], dict(f[1], target="r0.C3")], [f[0], dict(f[1], target="r2.C3")],
                      [f[0], dict(f[1], gap="other")], [f[0], dict(f[1], claim=replacement)],
                      [f[0], dict(f[1], verdict="SUPPORTED")], wrong,
                      [f[0], {"target": "r1.C3", "claim": proposal()["claims"][0]}]):
            with self.subTest(value=value):
                model = self.client(value, response([]))
                result = scenarios.run_case("G", client=model)
                self.assertEqual(model.complete.call_count, 3)
                self.assertFalse(result["review_complete"])
                self.assertEqual(len(result["claims"]), 2)
                self.assertEqual(result["gaps"], [QUESTIONS["agreement_version"], QUESTIONS["date"]])
                self.assertNotIn("均未列出", result["answer"])
                self.assertNotIn("保守", result["answer"])

    def test_second_review_can_retract_prior_text_and_reject_gap_substitution(self):
        model = self.client(fixes(), response(["C1", "C2", "G1", "G2"],
                         reject={"C2": {"verdict": "INSUFFICIENT", "need": "date"}}, missing=["容量"]))
        result = scenarios.run_case("G", client=model)
        self.assertFalse(result["review_complete"])
        self.assertNotIn("容量保留", result["answer"])
        self.assertIn("24 小时", result["answer"])
        self.assertEqual(result["gaps"], [QUESTIONS["agreement_version"], QUESTIONS["date"]])
        self.assertIn("missed_goal", result["diagnostics"])

    def test_first_slot_repair_never_claims_an_approved_target_after_renumbering(self):
        first = proposal()
        first["claims"] = [first["claims"][2], first["claims"][1], first["claims"][0]]
        first["gaps"] = ["terms", "agreement_version", "agreement_version"]
        entry = dict(with_citation()[1], target="r1.C1")
        model = Mock()
        model.complete.side_effect = [
            reply(first), response(["C2", "C3", "G1"]),
            reply({"repairs": [entry]}), response(["C1", "C2", "C3", "G1"]),
        ]
        result = scenarios.run_case("G", client=model)
        self.assertTrue(result["review_complete"])
        self.assertEqual(result["gaps"], [QUESTIONS["agreement_version"]])
        self.assertEqual([c["claim_ref"] for c in result["claims"]], ["r2.C1", "r1.C2", "r1.C3"])
        self.assertEqual([c["text"] for c in result["claims"][1:]],
                         [c["text"] for c in first["claims"][1:]])

    def test_only_one_slot_left_after_review_cannot_start_a_repair(self):
        model = self.client(fixes(), response([]), prefix=[
            reply(tool="list_evidence", args={}, number=1),
            reply(tool="read_evidence", args={"id": "E2"}, number=2),
            reply(tool="read_evidence", args={"id": "E3"}, number=3),
        ])
        result = scenarios.run_case("G", client=model)
        self.assertEqual(model.complete.call_count, 5)
        self.assertFalse(result["review_complete"])
        self.assertEqual(len(result["claims"]), 2)
        self.assertEqual(len(result["gaps"]), 2)
        self.assertEqual(result["usage"]["stages"][-1]["stage"], "review")

    def test_missing_goal_allows_normal_reinvestigation(self):
        fresh = g.script("G")[0]
        model = Mock()
        model.complete.side_effect = [
            reply(proposal()), response(["C1", "C2", "C4", "G1", "G2"], missing=["版本"],
                                        reject={"C4": {"verdict": "INSUFFICIENT"}}),
            reply(tool="read_document", args={"id": "E3"}, number=1),
            fresh, response(["C1", "C2", "G1"]),
        ]
        result = scenarios.run_case("G", client=model)
        self.assertEqual(result["actions"], ["read_document"])
        self.assertTrue(result["review_complete"])
        self.assertTrue(model.complete.call_args_list[2].kwargs["tools"])
        self.assertEqual(result["usage"]["web"]["http"], 0)

    def test_document_repair_is_internal_and_not_a_first_draft(self):
        model = Mock()
        model.complete.return_value = reply({"repairs": fixes()})
        result = scenarios.run_case("G", client=model)
        self.assertEqual(model.complete.call_count, 1)
        self.assertFalse(result["review_complete"])
        self.assertFalse(result["claims"])
        self.assertNotIn("r1.", result["answer"])

    def test_unresolved_version_cannot_be_replaced_by_a_date_question(self):
        edits = fixes()
        edits[0]["gap"] = "date"
        model = self.client(edits, response([]))
        result = scenarios.run_case("G", client=model)
        self.assertEqual(model.complete.call_count, 3)
        self.assertFalse(result["review_complete"])
        self.assertEqual(result["answer"].count(QUESTIONS["agreement_version"]), 1)

    def test_gap_introduced_by_repair_requires_its_own_verdict(self):
        first = proposal()
        first["gaps"] = ["agreement_version"]
        model = Mock()
        model.complete.side_effect = [
            reply(first),
            response(["C1", "C2", "C4", "G1"], reject={"C4": {"verdict": "INSUFFICIENT"}}),
            reply({"repairs": fixes()}),
            response(["C1", "C2", "G1", "G2"], reject={"G2": {"verdict": "INSUFFICIENT", "need": "date"}}),
        ]
        result = scenarios.run_case("G", client=model)
        self.assertFalse(result["review_complete"])
        self.assertEqual(result["gaps"], [QUESTIONS["agreement_version"]])
        self.assertEqual(payload(model.complete.call_args)["candidates"][-1]["claim_ref"], "r2.G2")

    def test_inadequate_second_citation_reports_the_original_slot(self):
        patch = with_citation()
        patch[1]["claim"]["refs"] = [{"id": "E1", "quote": "请核对两份规则"}]
        rec = Recorder("G", "repair")
        result = scenarios.run_case("G", client=self.client(patch, response([])), recorder=rec)
        self.assertFalse(result["review_complete"])
        blocked = [r["data"]["failures"] for r in rec.rows if r["data"].get("stage") == "validation"]
        self.assertEqual((blocked[-1][0]["target"], blocked[-1][0]["actual_documents"]), ("r1.C3", 0))
        self.assertNotIn("document_ids", json.dumps(result["telemetry"]))

    def test_a_rejected_question_cannot_return_via_a_different_claim(self):
        rejected = {"verdict": "INSUFFICIENT", "need": "date"}
        model = self.client(with_citation(), response(
            ["C1", "C2", "C3", "G1", "G2"], reject={"C3": rejected, "G2": rejected}))
        result = scenarios.run_case("G", client=model)
        self.assertFalse(result["review_complete"])
        self.assertEqual(result["gaps"], [QUESTIONS["agreement_version"]])
        self.assertNotIn("均未列出", result["answer"])

    def test_incomplete_review_never_releases_a_new_claim(self):
        for bad in (TimeoutError(), reply({"verdicts": []}), response(["C1", "C3", "G1", "G2"])):
            with self.subTest(bad=bad):
                model = self.client(with_citation(), bad)
                result = scenarios.run_case("G", client=model)
                self.assertFalse(result["review_complete"])
                self.assertNotIn("均未列出", result["answer"])
                self.assertEqual(len(result["claims"]), 2)
                self.assertIn("容量保留", result["answer"])

    def test_privacy_budget_and_no_new_call_after_missing_usage(self):
        def estimate(messages, tools):
            if '"problems"' in (messages[-1].get("content") or ""):
                return 119000
            return 300
        model = self.client(fixes(), response([]))
        result = scenarios.run_case("G", client=model, budget=Budget(estimate=estimate))
        self.assertEqual(model.complete.call_count, 2)
        self.assertEqual(len(result["claims"]), 2)
        self.assertFalse(result["review_complete"])
        self.assertEqual(len(result["gaps"]), 2)
        corrupted = reply({"repairs": fixes()})
        corrupted.pop("usage")
        model = Mock()
        model.complete.side_effect = [reply(proposal()), initial_review(), corrupted]
        result = scenarios.run_case("G", client=model)
        self.assertEqual(model.complete.call_count, 3)
        self.assertTrue(result["usage"]["usage_missing"])
        self.assertFalse(result["review_complete"])
        self.assertNotIn("均未列出", result["answer"])

    def test_changed_ledger_or_cancelled_task_cannot_apply_a_repair(self):
        for cancelled in (False, True):
            model = Mock()
            turn = Turn(client=model, **scenarios.case_input("G"), progress=lambda *_: None, guard=lambda: None,
                      approve=None, budget=Budget(), transport=scenarios.NoWeb())
            original = iter([reply(proposal()), initial_review(), reply({"repairs": fixes()})])
            def complete(*_, **options):
                if model.complete.call_count == 3:
                    if cancelled:
                        raise Cancelled()
                    turn.ledger.add("补充", "text", "适用范围改变", 1)
                return next(original)
            model.complete.side_effect = complete
            if cancelled:
                with self.assertRaises(Cancelled):
                    turn.run()
            else:
                result = turn.run()
                self.assertFalse(result["review_complete"])
                self.assertFalse(result["claims"])
                self.assertNotIn("24 小时", result["answer"])
