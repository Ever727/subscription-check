"""Regression from V3.3 to whole-draft approvals. No network."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from providers import deepseek
from storage.v3 import V3Service
from tests import test_v3_runtime as harness
from tests.test_v3_runtime import YES, REVISE, packet, preview, doc
from tests.test_v3_service import ident, send


def select(first=1, last=1, **extra):
    return json.dumps(dict(decision="approve_excerpt", first=first, last=last, **extra))


GOOD = "按你提供的页面，续费开关已关闭。〔E1〕"
UNKNOWN = "还需账单才能核对是否结清。〔E1〕"
BAD = "肯定没有其他费用。〔E99〕"


class WholeRelease(unittest.TestCase):
    def turn(self, *replies):
        fixture = harness.TurnTests()
        question = "续费关了吗？还有欠款吗？"
        result = fixture.execute(*replies, draft=preview(message=question, documents=[
            doc("U1", question, "user"), doc("E1", "续费已关闭。")]))
        self.calls = [packet(c) for c in fixture.wire.calls]
        return result

    def test_invalid_tail_requires_complete_repair_and_recheck(self):
        keep = GOOD + "\n\n" + UNKNOWN
        raw = keep + "\n\n" + BAD
        r = self.turn(raw, YES, keep, YES)
        self.assertEqual(r["review"], {"decision": "approve", "revision": 2})
        self.assertEqual(r["answer"], keep)
        self.assertEqual([c["label"] for c in r["citations"]], ["E1"])
        self.assertNotIn("memory", r)
        self.assertNotIn("E99", str(r))
        self.assertIn("unavailable_citation", r["diagnostics"])
        self.assertEqual([p["phase"] for p in self.calls], ["agent", "review", "repair", "recheck"])
        self.assertEqual(self.calls[1]["candidate"], raw)
        self.assertEqual(self.calls[-1]["candidate"], keep)
        self.assertTrue(all("paragraphs" not in p for p in self.calls))

    def test_only_current_full_text_survives_recheck_with_exact_whitespace(self):
        block = "  " + GOOD + "\r\n \t\r\n\r\n" + UNKNOWN
        result = self.turn(BAD, REVISE, block, YES)
        self.assertEqual(result["answer"], block)
        self.assertEqual(result["review"]["revision"], 2)
        self.assertEqual(self.calls[-1]["previous_candidate"], BAD)
        self.assertNotIn("paragraphs", self.calls[-1])
        r = self.turn(block, REVISE, GOOD + "\n\n" + UNKNOWN, select(1, 1))
        self.assertEqual(r["outcome"], "unavailable")
        self.assertNotIn(GOOD, str(r))

    def test_no_range_guessing_clamping_splicing_or_mixed_authority(self):
        txt = GOOD + "\n\n" + UNKNOWN + "\n\n" + BAD
        for bad in [select(0, 1), select(-1, 2), select(1, 4), select(2, 1), select(1, 3),
                    select(True, 2), select(1, 1.0), select("1", "2"), select([1, 3], 3),
                    select(1, 2, memory={}), select(1, 2, issues=[]), select(excerpt=GOOD),
                    '{"decision":"approve_excerpt","first":1}',
                    '{"decision":"approve","first":1,"last":1}',
                    '{"decision":"approve","paragraphs":[1]}',
                    '{"decision":"approve_excerpt","first":1,"first":2,"last":2}']:
            with self.subTest(receipt=bad):
                r = self.turn(txt, bad)
                self.assertEqual(r["outcome"], "unavailable")
                self.assertEqual(r["citations"], [])
                self.assertNotIn(GOOD, str(r))
                self.assertEqual(len(self.calls), 2)

    def test_no_numbered_release_for_any_range_or_draft_length(self):
        for n in (2, 3, 64, 65):
            txt = GOOD + "\n\n" + "\n\n".join(str(i) + UNKNOWN for i in range(n-1))
            for choose in [select(), select(1, n-1), select(2, n)]:
                for chain in ((txt, choose), (GOOD, REVISE, txt, choose)):
                    with self.subTest(n=n, receipt=choose, length=len(chain)):
                        r = self.turn(*chain)
                        self.assertEqual(r["outcome"], "unavailable")
                        self.assertNotIn("paragraphs", self.calls[-1])
                        self.assertNotIn(GOOD, str(r))
                        self.assertNotIn(UNKNOWN, str(r))

    def test_reviewer_cannot_send_replacement_text(self):
        for key in ("answer", "replacement", "excerpt", "candidate", "first", "scope"):
            r = self.turn(GOOD, json.dumps({"decision":"approve", key:BAD}))
            self.assertEqual(r["diagnostics"], ["review_invalid"])
            self.assertNotIn(BAD, str(r))
            self.assertNotIn(GOOD, str(r))

    def test_invalid_marker_is_private_to_repair_and_cannot_be_released(self):
        for marker in ("{{calc:fee=3/0}}", "{{calc:@fee}}", "{{calc:fee=3/0"):
            with self.subTest(marker=marker):
                broken = marker + " 元〔E1〕"
                draft = broken + "\n\n" + GOOD
                r = self.turn(draft, REVISE, GOOD, YES)
                _, review, repair, recheck = self.calls
                self.assertIn(marker, repair["candidate"])
                self.assertEqual(review["candidate"], recheck["previous_candidate"])
                self.assertNotIn("paragraphs", review)
                for msg in (review, recheck):
                    self.assertNotIn("fee", str(msg))
                    self.assertNotIn("{{calc:", str(msg))
                self.assertEqual(r["answer"], GOOD)
                r = self.turn(draft, select(2, 2))
                self.assertEqual(r["outcome"], "unavailable")
                self.assertEqual(self.turn(draft, select())["outcome"], "unavailable")

    def test_binding_limit_does_not_leak_internal_layout_in_review(self):
        bad = "{{calc:2*3}} 元 " * 32 + "{{calc:private=3*3}} 元〔E1〕"
        r = self.turn(GOOD + "\n\n" + bad, REVISE, GOOD, YES)
        self.assertEqual(r["answer"], GOOD)
        self.assertNotIn("private", str(self.calls[1]))
        self.assertIn("【无效算式】", self.calls[1]["candidate"])
        self.assertNotIn("calculations", r)

    def test_arithmetic_requires_complete_approved_replacement(self):
        base = "小计 {{calc:subtotal=4*14}} 元。〔E1〕"
        again = "该小计为 {{calc:@subtotal}} 元。〔E1〕"
        draft = "\n\n".join([base, again, "无关 {{calc:77*9}} 元。〔E1〕"])
        r = self.turn(draft, REVISE, again, YES)
        self.assertEqual(r["diagnostics"], ["invalid_calculation"])
        self.assertNotIn("calculations", r)
        r = self.turn(draft, REVISE, base + "\n\n" + again, YES)
        self.assertEqual(r["calculations"], [{"expression": "4*14", "value": "56.00"}])
        self.assertNotIn("77", r["answer"])
        self.assertNotIn("arithmetic_verified", str(r))

    def test_correct_arithmetic_is_not_authority_for_price_or_eligibility(self):
        formula = "月费 {{calc:fee=4*14}} 元，合计 {{calc:@fee+8}} 元。〔E1〕"
        r = self.turn(formula, REVISE, GOOD + "\n\n" + UNKNOWN, YES)
        _, review, repair, recheck = self.calls
        self.assertEqual(review["calculations"], [
            {"expression": "4*14", "value": "56.00", "arithmetic_verified": True},
            {"expression": "(4*14)+8", "value": "64.00", "arithmetic_verified": True}])
        self.assertIn("fee=4*14", str(repair["calculation_layout"]))
        self.assertNotIn("arithmetic_verified", str(repair))
        for p in (review, recheck):
            for private in ("calculation_layout", "fee=", "@fee"):
                self.assertNotIn(private, str(p))
        self.assertNotIn("calculations", recheck)
        self.assertNotIn("64", r["answer"])

    def test_memory_and_saved_history_only_keep_approved_content(self):
        wire = harness.Wire([GOOD + "\n\n" + BAD, REVISE, GOOD, YES])
        def factory(demo, key):
            return deepseek.DeepSeek(deepseek.create_connection(key), transport=wire)
        with TemporaryDirectory() as root:
            s = V3Service(Path(root), key="fixture", client_factory=factory)
            p = s.preview({**ident(s.new()), "demo": False, "message": "关了吗？",
                           "attachments": [{"name": "demo.txt", "data": "b2Zm"}]})
            saved = s.save(ident(send(s, p)))
            restarted = V3Service(Path(root), key="fixture", client_factory=factory)
            restored = restarted.read(saved["id"])
            r = restored["turns"][0]["result"]
            self.assertEqual(r["answer"], GOOD)
            self.assertEqual(r["review"], {"decision": "approve", "revision": 2})
            self.assertEqual(restored["tasks"][restored["active_task"]]["facts"], [])
            self.assertNotIn("E99", str(restored))
            p = restarted.preview({**ident(restored), "message": "再核对一次",
                                   "history_selection": [1], "demo": False})
            self.assertNotIn("E99", str(p))
            self.assertNotIn("肯定没有", str(p))
