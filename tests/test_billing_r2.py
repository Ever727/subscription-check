"""Synthetic R2 fee proposals. A compiled candidate still needs independent review."""
from copy import deepcopy
import unittest

from agent.billing_r2 import build_r2
from agent.evidence import EvidenceError
from agent.plan_inputs import normalize_plan
from agent.task_evidence import TaskLedger


def material(name, text, **fields):
    return dict(source_id=name, version=1, label="模拟材料", kind="text", content=text, **fields)


def ref(alias, quote, **fields):
    return dict(id=alias, quote=quote, **fields)


def book(message, materials, history=(), mode="normal"):
    task = dict(number=len(history) + 1, user_source_id="current")
    return TaskLedger(task, message, materials, history, mode)


def two_stages(*, supplement=True, message=None):
    original = "连续使用八个月共多少钱？"
    offer = material("intro", "甲套餐前 3 个月每月 16 元，之后按标准月费续费。本套餐仅收月费。")
    request, terms = ("E3", "E4") if supplement else ("E1", "E2")
    args = dict(goal="period_cost", currency="CNY", horizon="use", refs={
        "use": ref(request, "连续使用八个月"),
        "limit": ref(terms, "前 3 个月"),
        "offer": ref(terms, "每月 16 元"),
        "firstScope": ref(terms, "本套餐仅收月费"),
    }, charges=[dict(kind="recurring", basis="month", stages=[
        dict(price="offer", duration_ref="limit", scope_refs=["firstScope"])])])
    if not supplement:
        return book(original, [offer]), args
    renewal = material("renewal", "甲套餐标准月费每月 27 元，续费仅收月费。")
    ledger = book(message or "同一套餐，请接着算", [renewal], [
        dict(number=1, user_source_id="prior", message=original, mode="normal", materials=[offer])])
    ledger.r2_horizons = {(request, 0, "连续使用八个月")}
    args["refs"].update(follow=ref(terms, "之后按标准月费续费"), regular=ref("E2", "每月 27 元"),
                        renewalScope=ref("E2", "续费仅收月费"))
    args["charges"][0]["stages"].append(dict(price="regular", condition_refs=["follow"],
                                            scope_refs=["renewalScope"]))
    return ledger, args


def traces(plan):
    return [item["calculation"] for item in plan["items"]]


class BillingR2Tests(unittest.TestCase):
    def test_first_turn_partial_cost_and_exact_unpriced_interval(self):
        ledger, args = two_stages(supplement=False)
        before = deepcopy(args)
        result = build_r2(ledger, args, "P1")
        self.assertEqual(args, before)
        self.assertEqual(ledger.calculations, {})
        self.assertEqual(result["gaps"], ["price"])
        self.assertEqual(result["missing_ranges"], [dict(start=4, end=8, unit="months")])
        self.assertEqual(result["summary"]["missing_ranges"], result["missing_ranges"])
        self.assertEqual([(t["billing"]["role"], t["value"]) for t in traces(result)],
                         [("line", "48"), ("subtotal", "48")])

    def test_authorized_history_and_per_line_scopes_are_distinct(self):
        ledger, args = two_stages()
        plan = build_r2(ledger, args, "P1")
        first, second, total = traces(plan)
        self.assertEqual([first["value"], second["value"], total["value"]], ["48", "135", "183"])
        self.assertEqual(total["billing"]["depends_on"], ["P1.K1", "P1.K2"])
        self.assertEqual(total["billing"]["role"], "total")
        self.assertEqual(first["billing"]["scope_cites"], [ledger.citation(args["refs"]["firstScope"])])
        self.assertEqual(second["billing"]["scope_cites"], [ledger.citation(args["refs"]["renewalScope"])])
        self.assertEqual([second["billing"][k] for k in ("start", "end", "cycles")], [4, 8, 5])
        self.assertEqual(plan["summary"]["next"], "submit_answer")
        self.assertEqual(plan["summary"]["rows"][2]["amount"], "183")
        for scope in ("firstScope", "renewalScope"):
            self.assertIn(ledger.citation(args["refs"][scope]), plan["items"][-1]["evidence"])
        self.assertIn(ledger.citation(args["refs"]["follow"]), plan["items"][1]["evidence"])
        self.assertNotIn(ledger.citation(args["refs"]["follow"]), plan["items"][0]["evidence"])
        with self.assertRaises(EvidenceError):
            normalize_plan(ledger, args)  # Old protocol still refuses this history.

    def test_history_requires_the_exact_authorized_occurrence_even_in_correction_mode(self):
        for mode in ("normal", "correction"):
            for allowed in (set(), {("E3", 0, "八个月")}, {("E3", 1, "连续使用八个月")}):
                ledger, args = two_stages()
                ledger.mode, ledger.r2_horizons = mode, allowed
                with self.subTest(mode=mode, selected=allowed), self.assertRaises(EvidenceError):
                    build_r2(ledger, args, "P1")

    def test_term_duration_cannot_replace_user_selection(self):
        ledger, args = two_stages()
        args["horizon"] = "limit"
        with self.assertRaises(EvidenceError) as caught:
            build_r2(ledger, args, "P1")
        self.assertEqual(caught.exception.code, "wrong_duration_source")
        self.assertEqual(caught.exception.errors[0]["candidate_sources"], ["E3"])

    def test_explicit_new_period_and_unresolved_alternative(self):
        ledger, args = two_stages(message="改按四个月算。")
        args["refs"]["use"] = ref("E1", "四个月")
        self.assertEqual([r["value"] for r in traces(build_r2(ledger, args, "P2"))], ["48", "27", "75"])
        ledger, args = two_stages(message="四个月或八个月，还没决定。")
        args["refs"]["use"] = ref("E1", "四个月")
        with self.assertRaises(EvidenceError):
            build_r2(ledger, args, "P2")

    def test_scope_loss_does_not_invalidate_price_or_borrow_other_scope(self):
        ledger, args = two_stages()
        del args["charges"][0]["stages"][1]["scope_refs"]
        result = build_r2(ledger, args, "P1")
        first, second, summary = traces(result)
        self.assertTrue(first["billing"]["scope_cites"])
        self.assertEqual(second["billing"]["scope_cites"], [])
        self.assertEqual((summary["value"], summary["billing"]["role"]), ("183", "subtotal"))
        self.assertNotIn(ledger.citation(args["refs"]["renewalScope"]), result["items"][-1]["evidence"])
        args["coverage_refs"] = ["firstScope", "renewalScope"]
        with self.assertRaises(EvidenceError):
            build_r2(ledger, args, "P1")

    def test_unresolved_or_user_scope_cannot_create_a_total(self):
        for bad in ("use", "notDefined"):
            ledger, args = two_stages()
            args["charges"][0]["stages"][0]["scope_refs"] = [bad]
            with self.subTest(bad=bad), self.assertRaises(EvidenceError):
                build_r2(ledger, args, "P1")
        ledger, args = two_stages()
        ledger.records["E2"]["truncated"] = True
        self.assertEqual(traces(build_r2(ledger, args, "P1"))[-1]["billing"]["role"], "subtotal")

    def test_only_in_period_stages_supply_scope(self):
        ledger, args = two_stages(message="改按两个月算")
        args["refs"]["use"] = ref("E1", "两个月")
        args["charges"][0]["stages"][1].pop("scope_refs")
        result = build_r2(ledger, args, "P2")
        self.assertEqual([r["value"] for r in traces(result)], ["32", "32"])
        self.assertEqual(traces(result)[-1]["billing"]["role"], "total")
        self.assertNotIn("renewal", {e["source_id"] for e in result["items"][-1]["evidence"]})

    def test_semantic_eligibility_and_cross_page_scope_reach_review(self):
        ledger = book("请计算四个月。", [
            material("account", "账户认证结果为有效在校学生。"),
            material("fees", "仅限学生，月费19元。"),
            material("scope", "上述款项已包含本次订单全部应付款。")])
        args = dict(goal="period_cost", currency="CNY", horizon="term", output="fees_only", refs={
            "term": ref("E1", "四个月"), "identity": ref("E2", "有效在校学生"),
            "fee": ref("E3", "月费19元"), "scope": ref("E4", "上述款项已包含本次订单全部应付款"),
        }, charges=[dict(kind="recurring", basis="month", price="fee",
                         condition_refs=["identity"], scope_refs=["scope"])])
        result = build_r2(ledger, args, "P1")
        self.assertEqual(result["summary"]["next"], "review")
        self.assertEqual(traces(result)[-1]["billing"]["role"], "total")
        self.assertIn(ledger.citation(args["refs"]["identity"]), result["items"][0]["evidence"])

    def test_once_requires_an_explicit_event_even_when_opening_is_mentioned(self):
        ledger = book("请按新开通，连续使用四个月计算。", [
            material("fees", "月费19元，另收一次性服务费4元。仅收以上两项。")])
        args = dict(goal="period_cost", currency="CNY", horizon="term", refs={
            "term": ref("E1", "四个月"), "event": ref("E1", "新开通"),
            "fee": ref("E2", "月费19元"), "once": ref("E2", "服务费4元"), "scope": ref("E2", "仅收以上两项"),
        }, charges=[dict(kind="recurring", basis="month", price="fee", scope_refs=["scope"]),
                    dict(kind="once", label="服务费", price="once", scope_refs=["scope"])])
        result = build_r2(ledger, args, "P1")
        self.assertEqual(result["gaps"], ["activation"])
        self.assertEqual([(t["billing"]["role"], t["value"]) for t in traces(result)],
                         [("line", "76"), ("subtotal", "76")])
        args["charges"][1]["event"] = "event"
        result = build_r2(ledger, args, "P2")
        self.assertEqual([r["value"] for r in traces(result)], ["76", "4", "80"])
        self.assertIn("服务费", result["items"][1]["text"])
        self.assertNotIn("开通费", result["items"][1]["text"])
        self.assertIn(ledger.citation(args["refs"]["event"]), result["items"][1]["evidence"])

    def test_repeated_price_needs_a_selected_location(self):
        text = "甲套餐月费19元。乙套餐月费19元。"
        ledger = book("算两个月。", [material("fees", text)])
        args = dict(goal="period_cost", currency="CNY", horizon="term",
                    refs={"term": ref("E1", "两个月"), "fee": ref("E2", "月费19元")},
                    charges=[dict(kind="recurring", basis="month", price="fee")])
        with self.assertRaises(EvidenceError):
            build_r2(ledger, args, "P1")
        for position in (text.index("月费"), text.rindex("月费")):
            args["refs"]["fee"]["offset"] = position
            plan = build_r2(ledger, args, "P1")
            self.assertEqual(traces(plan)[0]["billing"]["price_ref"]["offset"], position + 2)

    def test_hard_numeric_and_source_guards_remain(self):
        for key, override in (("offer", {"value":"17"}), ("regular", {"unit":"months"}),
                              ("regular", {"currency":"USD"}), ("regular", {"quote":"每月 99 元"}),
                              ("use", {"version":2})):
            ledger, args = two_stages()
            args["refs"][key].update(override)
            with self.subTest(key=key, override=override), self.assertRaises(EvidenceError):
                build_r2(ledger, args, "P1")
