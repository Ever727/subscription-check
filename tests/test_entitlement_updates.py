"""Account-benefit evidence stays attached to its operation snapshot (offline)."""

from copy import deepcopy
import json
import unittest
from unittest.mock import Mock

from answer_writer import compose_answer, evidence_registry, validate_reply
from chat_agent import analyze_chat
from exit_task import apply_review, render_context, summary_for_model
from test_agent import PNG, finding, upload, turn, client_with


OLD_DATE = "2026年12月31日23:59"
NEW_DATE = "2026年12月20日23:59"


def run(message="", observations=(), previous=None, kind="supplement", image=False):
    client = client_with(turn(observations=observations, same_subscription=True, stage="exit", focus="cancel"))
    return analyze_chat({"message": message, "consent": True, "update_kind": kind,
                         "attachments": [upload("processed.png", PNG)] if image else []},
                        lambda: client, previous=previous)


def row(result, field):
    return next(item for item in result.answer["task"]["items"] if item["field"] == field)


def before():
    text = f"关闭后本期会员权益继续有效。本期会员有效至 {OLD_DATE}。"
    return run(text, [finding("entitlement", "retained", "关闭后本期会员权益继续有效"),
                      finding("entitlement_end", OLD_DATE, f"本期会员有效至 {OLD_DATE}")])


def result_page(previous=None, date=NEW_DATE):
    quote = f"本期会员权益继续有效至 {date}"
    return run(observations=[finding("renewal_state", "closed", "自动续费已关闭", "F1"),
                             finding("entitlement", "retained", quote, "F1"),
                             finding("entitlement_end", date, quote, "F1")],
               previous=previous, kind="result", image=True)


class EntitlementUpdatesTest(unittest.TestCase):
    def test_direct_image_statement_is_accepted_for_result_page(self):
        observation = finding("entitlement", "retained", "本期会员权益继续有效至", "F1")
        self.assertEqual(row(run(observations=[observation], image=True), "entitlement")["status"], "unknown")
        result = run(observations=[observation], kind="result", image=True)
        self.assertEqual(row(result, "entitlement")["status"], "review")
        evidence = result.context["observations"][0][2]
        self.assertEqual(evidence["provenance"], "post_operation_material")
        self.assertTrue(evidence["requires_review"])

    def test_unasserted_or_unrelated_image_text_is_not_retained(self):
        for quote in ("自动续费已关闭", "本期会员权益可能继续有效", "本期会员权益不再继续有效",
                      "本期会员权益不会继续有效", "不能确认本期会员权益继续有效", "本期会员权益继续有效吗？",
                      "如果本期会员权益继续有效", "假设本期会员权益继续有效", "希望本期会员权益继续有效"):
            with self.subTest(quote=quote):
                result = run(observations=[finding("entitlement", "retained", quote, "F1")], kind="result", image=True)
                self.assertEqual(row(result, "entitlement")["status"], "unknown")

    def test_cropped_text_negation_is_not_accepted(self):
        result = run("不能确认本期会员权益继续有效。", [finding("entitlement", "retained", "本期会员权益继续有效")], kind="result")
        self.assertEqual(row(result, "entitlement")["status"], "unknown")

    def test_date_needs_its_label_even_with_other_same_image_evidence(self):
        result = run(observations=[finding("entitlement", "retained", "本期会员权益继续有效至", "F1"),
                                  finding("entitlement_end", NEW_DATE, NEW_DATE, "F1")], kind="result", image=True)
        self.assertEqual(row(result, "entitlement")["status"], "review")
        self.assertEqual(row(result, "entitlement_end")["status"], "unknown")
        self.assertTrue(any(d["field"] == "entitlement_end" and "标签" in d["reason"] for d in result.answer["diagnostics"]))

    def test_full_label_and_date_can_support_two_fields(self):
        result = result_page()
        for field in ("entitlement", "entitlement_end"):
            self.assertEqual(row(result, field)["status"], "review")
        registry = evidence_registry(result.answer)
        self.assertTrue(any(set(item["fields"]) == {"entitlement", "entitlement_end"} for item in registry.values()))

    def test_text_rule_consequence_is_restored_as_rule_not_account_state(self):
        text = "关闭自动续费后，下一期停止自动扣费，本期已付会员权益继续有效至本期到期时间。"
        entry = {**finding("entitlement", "retained", "本期已付会员权益继续有效至本期到期时间。"),
                 "scope_quote": "关闭自动续费后"}
        result = run(text, [entry])
        self.assertEqual(row(result, "entitlement")["status"], "unknown")
        self.assertEqual(row(result, "entitlement_terms")["values"][0]["text"], text)

    def test_separate_scope_passages_are_never_joined(self):
        text = "另一套餐关闭自动续费后。\n本期已付会员权益继续有效至本期到期时间。"
        entry = {**finding("entitlement", "retained", "本期已付会员权益继续有效至本期到期时间。"),
                 "scope_quote": "关闭自动续费后"}
        result = run(text, [entry])
        self.assertEqual(row(result, "entitlement")["status"], "unknown")
        self.assertEqual(row(result, "entitlement_terms")["status"], "unknown")

    def test_result_missing_benefits_expires_old_state_and_date(self):
        old = before()
        result = run("自动续费已关闭", [finding("renewal_state", "closed", "自动续费已关闭")], old.context, "result")
        for field in ("entitlement", "entitlement_end"):
            self.assertEqual(row(result, field)["status"], "unknown")
            self.assertFalse(any(item["field"] == field for item in result.answer["reviews"]))
        self.assertNotIn(OLD_DATE, json.dumps(summary_for_model(result.context), ensure_ascii=False))
        self.assertNotIn(OLD_DATE, json.dumps(evidence_registry(result.answer), ensure_ascii=False))
        self.assertEqual(len(result.context["observations"]), 3)
        self.assertEqual(old.context["observations"][0][2]["validity"], "active")

    def test_changed_result_date_is_current_not_a_conflict_with_old_date(self):
        result = result_page(before().context)
        self.assertEqual(row(result, "entitlement_end")["status"], "review")
        self.assertEqual([v["text"] for v in row(result, "entitlement_end")["values"]], [NEW_DATE])
        self.assertEqual([v["text"] for v in row(result, "entitlement")["values"]], ["材料说明本期权益继续有效"])

    def test_rules_survive_result_snapshot_change(self):
        rule = "关闭后会员权益持续至已付费周期结束。"
        prior = run(rule, [finding("entitlement_terms", rule, rule)])
        result = run("操作后页面没有权益文字", previous=prior.context, kind="result")
        self.assertEqual(row(result, "entitlement_terms")["values"][0]["text"], rule)
        self.assertEqual(row(result, "entitlement")["status"], "unknown")

    def test_conflicting_current_observations_remain_conflict(self):
        entries = [finding("entitlement", "retained", "本期会员权益继续有效", "F1"),
                   finding("entitlement", "ends", "本期会员权益立即失效", "F1")]
        result = run(observations=entries, kind="result", image=True)
        self.assertEqual(row(result, "entitlement")["status"], "conflict")
        self.assertEqual(len(result.answer["reviews"]), 2)

    def test_supplement_does_not_silently_select_different_date(self):
        prior = result_page()
        result = run(f"本期会员有效至 {OLD_DATE}", [finding("entitlement_end", OLD_DATE, f"本期会员有效至 {OLD_DATE}")], prior.context)
        self.assertEqual(row(result, "entitlement_end")["status"], "conflict")

    def test_confirmations_apply_to_new_evidence_in_followup(self):
        result = result_page(before().context)
        confirmed = apply_review(result.context, [{"evidence_id": r["evidence_id"], "action": "confirm"} for r in result.answer["reviews"]])
        followup = run("现在还能继续看吗？", previous=confirmed)
        for field in ("entitlement", "entitlement_end"):
            self.assertEqual(row(followup, field)["status"], "found")
            source = row(followup, field)["values"][0]["sources"][0]
            self.assertEqual(source["turn"], 2)
            self.assertEqual(source["provenance"], "user_confirmed")
        self.assertNotIn(OLD_DATE, json.dumps(summary_for_model(followup.context), ensure_ascii=False))

    def test_legacy_old_evidence_cannot_be_confirmed_by_stale_page(self):
        prior = before()
        context = deepcopy(prior.context)
        context["result_turn"] = 2
        for _, _, evidence in context["observations"]:
            evidence.pop("validity", None)
            with self.assertRaises(ValueError):
                apply_review(context, [{"evidence_id": evidence["id"], "action": "confirm"}])

    def test_new_task_does_not_keep_previous_entitlements(self):
        result = run("另一项订阅", previous=result_page().context, kind="new_task")
        self.assertEqual(row(result, "entitlement")["status"], "unknown")
        self.assertEqual(row(result, "entitlement_end")["status"], "unknown")

    def test_writer_receives_current_status_and_current_citations(self):
        result = result_page(before().context)
        registry = evidence_registry(result.answer)
        refs = [ref for ref, entry in registry.items() if "entitlement" in entry["fields"]]
        client = Mock()
        client.create.return_value = {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps({
            "paragraphs": [{"text": f"提交的页面显示，本期会员权益继续有效至 {NEW_DATE}。", "citations": refs}], "follow_up": ""})}]}]}
        reply = compose_answer(client, "本期还能用吗？", result.answer, result.context)
        self.assertEqual(reply["status"], "complete")
        content = json.loads(client.create.call_args.kwargs["input"][0]["content"][0]["text"])
        self.assertEqual(content["task_state"]["result_turn"], 2)
        state = next(r for r in content["task_state"]["items"] if r["field"] == "entitlement")
        self.assertEqual(state["status"], "review")
        self.assertEqual(state["citations"], refs)
        self.assertNotIn(OLD_DATE, json.dumps(content, ensure_ascii=False))

    def test_writer_cannot_claim_retained_from_closed_state_only(self):
        result = run("自动续费已关闭", [finding("renewal_state", "closed", "自动续费已关闭")], before().context, "result")
        registry = evidence_registry(result.answer)
        for text in ("现在仍可继续观看。", "本期会员权益继续有效。", f"本期会员有效至 {OLD_DATE}。"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                validate_reply({"paragraphs": [{"text": text, "citations": list(registry)}], "follow_up": ""}, registry, "zh-CN", result.answer)
        payload = {"paragraphs": [{"text": "页面显示续费已关闭，但尚不能确认现在仍可继续观看。", "citations": list(registry)}], "follow_up": ""}
        self.assertEqual(validate_reply(payload, registry, "zh-CN", result.answer)["status"], "complete")

    def test_current_benefit_claim_must_cite_the_benefit_field(self):
        result = result_page()
        registry = evidence_registry(result.answer)
        refs = [ref for ref, entry in registry.items() if "renewal_state" in entry["fields"]]
        with self.assertRaises(ValueError):
            validate_reply({"paragraphs": [{"text": "现在仍可继续观看。", "citations": refs}], "follow_up": ""}, registry, "zh-CN", result.answer)


if __name__ == "__main__":
    unittest.main()
