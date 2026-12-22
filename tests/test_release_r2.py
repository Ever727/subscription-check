"""Offline checks of verdict handling. These do not measure model accuracy."""
from copy import deepcopy
import unittest

from agent.release_r2 import publish
from tests.test_publication_v25 import billing, mixed, released, states, support


def packet(*, fees=False):
    data = billing() if fees else mixed()
    data.setdefault("plans", [])
    data["gaps"][0]["text"] = "请补充关闭续费后收藏如何处理的条款。"
    review = data["review"]
    del review["coverage"]
    review.update(goals=[{"id": "Q1", "status": "complete"}, {"id": "Q2", "status": "waiting"}], issues=[])
    return data


class Receipt(unittest.TestCase):
    def test_links_are_derived_once_and_prompt_is_verbatim(self):
        item = packet()
        before = deepcopy(item)
        result = publish(**item)
        self.assertEqual(item, before)
        self.assertEqual(result["gaps"], [item["gaps"][0]["text"]])
        self.assertEqual([q["by"] for q in result["questions"]], [["C1"], ["G1"]])
        self.assertEqual(states(result), ["answered", "waiting"])
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["review_complete"])
        self.assertNotIn("未经核实", str(result))

    def test_order_independent_and_missing_item_local(self):
        item = packet()
        first = publish(**item)
        item["review"]["decisions"].reverse()
        item["review"]["goals"].reverse()
        self.assertEqual(first, publish(**item))
        item["review"]["decisions"].pop(0)
        result = publish(**item)
        self.assertEqual(released(result), ["C1"])
        self.assertFalse(result["gaps"])
        self.assertEqual(states(result), ["answered", "unverified"])
        self.assertEqual(result["review_status"], "incomplete")

    def test_no_complete_goal_without_verdict(self):
        item = packet()
        item["review"]["goals"].clear()
        result = publish(**item)
        self.assertEqual(released(result), ["C1"])
        self.assertTrue(result["gaps"])
        self.assertEqual(states(result), ["partial", "waiting"])
        self.assertFalse(result["review_complete"])

    def test_invalid_receipt_releases_nothing(self):
        for patch in (dict(coverage=[]), dict(decisions=support("C1", "C1")), dict(decisions=support("C10")),
                      dict(goals=[{"id": "Q3", "status": "open"}]),
                      dict(goals=[{"id": "Q1", "status": "open"}] * 2),
                      dict(decisions=[{"id": "C1", "verdict": "SUPPORTED", "text": "替换内容"}]),
                      dict(issues=[dict(code="missing_answer", targets=["Q1"], affected=["G1"],
                                        sources=[], next="repair")]), dict(issues=[None])):
            with self.subTest(patch=patch):
                item = packet()
                item["review"].update(patch)
                result = publish(**item)
                self.assertEqual(result["review_status"], "invalid")
                self.assertFalse(result["answer"])

    def test_unmapped_goal_is_tied_to_user_text(self):
        item = packet()
        item["user_sources"] = {"E1": "收藏是否保留，是否还欠款？"}
        issue = {"code": "unmapped_goal", "anchors": [{"id": "E1", "quote": "是否还欠款"}],
                 "sources": ["E2"], "next": "repair"}
        item["review"]["issues"] = [issue]
        result = publish(**item)
        self.assertEqual(result["questions"][-1]["intent"], "是否还欠款")
        self.assertEqual(result["issues"][-1]["targets"], ["Q3"])
        issue["anchors"][0]["quote"] = "不存在的原问"
        self.assertFalse(publish(**item)["answer"])

    def test_condition_and_conflict(self):
        item = packet()
        vote = item["review"]["decisions"][0]
        vote.update(verdict="CONDITIONAL", condition="若已预约")
        self.assertFalse(publish(**item)["claims"])
        item["claims"][0]["text"] = "若已预约，可继续上课。"
        self.assertEqual(states(publish(**item)), ["conditional", "waiting"])
        item["refs"]["R2"] = {"id": "E3", "quote": "已预约课程随时取消"}
        item["review"]["decisions"][0] = dict(id="C1", verdict="CONFLICTING", opposing_refs=["R1", "R2"])
        self.assertEqual(states(publish(**item)), ["conflict", "waiting"])

    def test_dependencies_must_match_frozen_question(self):
        for parent in ("C1", "C99"):
            item = packet()
            item["claims"][0]["depends_on"] = [parent]
            self.assertEqual(publish(**item)["review_status"], "invalid")
        item = packet()
        item["claims"].append(dict(id="C2", targets=["Q2"], text="另一问", refs=["R1"], depends_on=["C1"]))
        self.assertEqual(publish(**item)["review_status"], "invalid")


class Fees(unittest.TestCase):
    def test_rejected_explanation_does_not_erase_table(self):
        item = packet(fees=True)
        item["claims"].append(dict(id="C3", targets=["Q1"], text="错误说明", depends_on=["C2"]))
        item["review"]["decisions"].append(dict(id="C3", verdict="INSUFFICIENT"))
        result = publish(**item)
        self.assertEqual(released(result), ["C1", "C2"])
        self.assertNotIn("错误说明", result["answer"])
        self.assertEqual(states(result), ["partial", "waiting"])
        self.assertEqual(result["issues"][0]["affected"], ["C3"])

    def test_rejected_line_also_withholds_total_and_explanation(self):
        item = packet(fees=True)
        item["claims"].append(dict(id="C3", targets=["Q1"], text="解释", depends_on=["C2"]))
        item["review"]["decisions"].extend(support("C3"))
        item["review"]["decisions"][0]["verdict"] = "INSUFFICIENT"
        self.assertFalse(released(publish(**item)))

    def test_unlinked_charge_from_authorized_original(self):
        item = packet(fees=True)
        text = "另付服务费4元"
        item["source_ids"] = {"E8": {"kind": "text", "content": text, "read_ranges": [[0, len(text)]]}}
        gone = {"line": None, "ref": {"id": "E8", "quote": text}, "scope_refs": []}
        item["review"]["fee_checks"][0]["items"].append(gone)
        result = publish(**item)
        self.assertEqual(released(result), ["C1"])
        self.assertEqual(result["issues"][0]["sources"], ["E8"])
        self.assertEqual(result["issues"][0]["code"], "missing_charge")
        item["source_ids"]["E8"]["read_ranges"].clear()
        self.assertEqual(publish(**item)["review_status"], "invalid")

    def test_omission_reported_against_plan_or_question(self):
        for reference in ("P1", "Q1", "P1.K2"):
            item = packet(fees=True)
            item["review"]["issues"] = [dict(code="missing_charge", affected=[reference],
                                                    sources=["R5"], next="recalculate")]
            self.assertEqual(released(publish(**item)), ["C1"])

    def test_missing_fee_check_or_wrong_scope_only_blocks_complete_total(self):
        for change in ("missing", "unresolved", "wrong_scope", "wrong_price"):
            item = packet(fees=True)
            check = item["review"]["fee_checks"][0]
            if change == "missing":
                del item["review"]["fee_checks"]
            elif change == "unresolved":
                check["unresolved"] = ["要确认实际身份"]
            elif change == "wrong_scope":
                check["items"][0]["scope_refs"] = ["R2"]
            else:
                check["items"][0]["ref"] = "R4"
            result = publish(**item)
            self.assertEqual(released(result), ["C1"])
            self.assertEqual(result["review_status"], "incomplete")

    def test_alternate_and_its_explanation_are_never_published_alongside_total(self):
        item = packet(fees=True)
        subtotal = deepcopy(item["claims"][-1])
        subtotal.update(id="C3", text="已知项目小计18元。")
        subtotal["calculation"]["billing"]["role"] = "subtotal"
        item["plans"][0]["subtotal"] = "C3"
        item["claims"].extend([subtotal, dict(id="C4", targets=["Q1"], text="小计说明", depends_on=["C3"])])
        item["review"]["decisions"].extend(support("C3", "C4"))
        self.assertEqual(released(publish(**item)), ["C1", "C2"])
        del item["review"]["fee_checks"]
        self.assertEqual(released(publish(**item)), ["C1", "C3", "C4"])
        item["review"]["decisions"].pop(-2)
        self.assertEqual(released(publish(**item)), ["C1"])
