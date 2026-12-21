"""Offline evidence and review boundary checks. Only synthetic inputs."""
import unittest

from agent.budget import Budget
from agent.evidence import EvidenceError, Ledger, compact, figures
from agent.reviewer import adjudicate, prepare
from agent.tools import Tools


def source(value, quote, unit="money", key="E1", **extra):
    return {"id": key, "quote": quote, "unit": unit, "value": str(value), **extra}


def claim(text, quote, key="E1", calculation=None, **fields):
    row = {"text": text, "refs": [{"id": key, "quote": quote, **fields}]}
    if calculation:
        row["calculation"] = calculation
    return row


def prepare_claims(ledger, *claims):
    return prepare(ledger, {"claims": list(claims), "gaps": []})


def correction(old, new, basis="付款页面"):
    return f"用户更正识别\n原值 {old}\n新值 {new}\n依据与来源 {basis}"


def tools_for(ledger):
    return Tools(ledger, {}, lambda: None, None, Budget(), None, lambda *args: None)


class LedgerTests(unittest.TestCase):
    def test_e02_versioned_directory_duplicate_and_task_local_ids(self):
        ledger = Ledger("先核对", [], [], "normal")
        tools = tools_for(ledger)
        original = tools.execute("list_evidence", {})
        version = ledger.version
        self.assertEqual(original, tools.execute("list_evidence", {}))
        page = {"title": "合成条款", "url": "https://fixture.invalid/rule", "text": "每月10元"}
        self.assertEqual(ledger.web(page), "E2")
        self.assertGreater(ledger.version, version)
        version = ledger.version
        self.assertEqual([r["id"] for r in tools.execute("list_evidence", {})], ["E1", "E2"])
        self.assertEqual(ledger.web(page), "E2")
        self.assertEqual(version, ledger.version)
        self.assertEqual(len(ledger.new_sources), 1)
        switched = Ledger("换渠道", [], [{"message": "原渠道", "sources": ledger.new_sources}], "switch")
        with self.assertRaises(EvidenceError):
            switched.citation({"id": "E2", "quote": "每月10元"})
        self.assertNotIn("原渠道", switched.payload({}))

    def test_e03_text_paging_and_truncated_source(self):
        content = "📃" * 5000 + "完"
        ledger = Ledger("用户", [{"label": "原页", "kind": "text", "content": content}], [], "normal")
        ledger.web({"title": "网页", "text": "片段", "url": "https://fixture.invalid/", "truncated": True})
        for tool in ("read_document", "read_evidence"):
            tools = tools_for(ledger)
            first, last = [tools.execute(tool, {"id": "E2", "offset": n}) for n in (0, 5000)]
            self.assertEqual(first["text"] + last["text"], content)
            self.assertTrue(first["more"])
            self.assertFalse(last["more"] or last["truncated"])
            self.assertEqual(tools.execute(tool, {"id": "E2", "offset": 5001})["text"], "")
            for pos in (-1, True, 5002):
                with self.assertRaises(ValueError):
                    ledger.excerpt("E2", pos)
        self.assertTrue(ledger.excerpt("E3")["truncated"])
        self.assertFalse(ledger.excerpt("E3")["more"])
        for key in ("E1", "E3", "E9"):
            with self.assertRaises(ValueError):
                tools.execute("read_document", {"id": key})

    def test_e04_image_anchor_is_not_text_and_cannot_show_current_status(self):
        image = {"kind": "image", "page": 7, "label": "合成选页", "content": "data:image/png;base64,AA=="}
        ledger = Ledger("操作后", [image], [{"message": "之前", "materials": [image]}], "after")
        tools = tools_for(ledger)
        version = ledger.version
        result = tools.execute("inspect_image", {"id": "E2", "region": "右上角"})
        self.assertEqual(result["page"], 7)
        self.assertNotIn("text", result)
        self.assertEqual(version, ledger.version)
        with self.assertRaises(EvidenceError):
            ledger.excerpt("E2", 0)
        with self.assertRaises(ValueError):
            tools.execute("read_evidence", {"id": "E2", "offset": 0})
        for fields in ({"region": " "}, {"offset": 0, "region": "顶部"}):
            with self.assertRaises(EvidenceError):
                ledger.citation({"id": "E2", "quote": "已关", **fields})
        ok, bad = prepare_claims(ledger, claim("已关", "已关", "E2", region="顶部"),
                                 claim("仍开启", "仍开启", "E4", region="顶部"))
        self.assertEqual(bad.codes, {"C2": "superseded_input"})
        self.assertIn("待用户核对", ok[0]["evidence"][0]["label"])
        self.assertNotIn("base64", compact(ok))

    def test_e05_keep_opposing_materials_and_reject_bad_offsets(self):
        ledger = Ledger("补充", [{"kind": "text", "content": "次月生效", "label": "新"}],
                        [{"message": "立即生效"}], "normal")
        refs = [ledger.citation({"id": key, "quote": quote})
                for key, quote in (("E2", "次月生效"), ("E3", "立即生效"))]
        self.assertEqual([r["turn"] for r in refs], [2, 1])
        self.assertNotIn("corrections", refs[1])
        with self.assertRaises(EvidenceError):
            ledger.citation({"id": "E2", "quote": "次日生效"})


class DocumentCheckTests(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger("核对两份规则。", [
            {"kind": "text", "label": "甲", "content": "提前24小时。容量保留至期末。"},
            {"kind": "text", "label": "乙", "content": "提前48小时。容量保留至期末。"},
        ], [], "normal")
        self.request = {"id": "E1", "quote": "核对两份规则"}
        self.time_a = {"id": "E2", "quote": "提前24小时"}
        self.time_b = {"id": "E3", "quote": "提前48小时"}
        self.capacity = {"id": "E2", "quote": "容量保留至期末"}

    def test_interrogative_one_keeps_adjacent_numbers_and_offsets(self):
        for question in ("哪一份生效", "哪一份对本次订单生效", "哪一份协议生效", "哪 一 份规则优先"):
            with self.subTest(question=question):
                text = f"无法确定{question}，甲写提前24小时，乙写提前48小时。"
                self.assertEqual([text[f.start:f.end] for f in figures(text)], ["24", "48"])
                ok, bad = prepare_claims(self.ledger, {"text": text, "refs": [self.time_a, self.time_b]})
                self.assertFalse(bad)
                self.assertEqual(ok[0]["text"], text)

    def test_numeric_pass_does_not_approve_a_recommendation(self):
        proposal = {"text": "不清楚哪一份生效，建议保守按48小时办理。", "refs": [self.time_a, self.time_b]}
        ok, bad = prepare_claims(self.ledger, proposal)
        self.assertFalse(bad)
        review = compact({"verdicts": [{"id": "C1", "verdict": "INSUFFICIENT", "need": "agreement_version"}],
                          "missing": [], "retry": False})
        accepted, _, failed, _, _ = adjudicate(ok, review)
        self.assertFalse(accepted)
        self.assertEqual(failed[0]["issue"], "INSUFFICIENT")

    def test_which_does_not_disable_real_quantities_or_money_checks(self):
        text = "哪一份协议生效？我购买一份套餐，每份10元，另有两份协议。"
        self.assertEqual([(f.value, f.unit) for f in figures(text)],
                         [(1, "count"), (10, "money"), (2, "documents")])
        ledger = Ledger(text, [], [], "normal")
        rows = {"n": source(1, "购买一份套餐", "count"), "price": source(10, "每份10元")}
        self.assertEqual(ledger.compute("n*price", "CNY", rows)["value"], "10")
        for quote in ("哪一份协议", "两份协议"):
            with self.assertRaises(EvidenceError):
                ledger.compute("n*price", "CNY", {**rows, "n": source(1, quote, "count")})
        ok, bad = prepare_claims(ledger, claim("哪一份协议生效？每份11元。", text))
        self.assertFalse(ok)
        self.assertEqual(bad.codes, {"C1": "amount_mismatch"})

    def test_only_verified_and_distinct_documents_enter_repair_details(self):
        ok, bad = prepare_claims(self.ledger,
            claim("甲要求提前24小时。", "提前24小时", "E2"),
            claim("乙要求提前48小时。", "提前48小时", "E3"),
            {"text": "两份条款均写明容量保留至期末。", "refs": [
                self.request, self.capacity, self.time_a, self.capacity]},
            {"text": "两份规则的时限不一致。", "refs": [self.time_a, self.time_b]},
            {"text": "两份条款没有具体日期。", "refs": [self.request]},
            claim("两份条款均可用。", "伪造的内容", "E999"))
        self.assertEqual([c["id"] for c in ok], ["C1", "C2", "C4"])
        self.assertEqual(bad.codes, {"C3": "document_count_mismatch", "C5": "document_count_mismatch",
                                     "C6": "stale_reference"})
        self.assertEqual(set(bad.details), {"C3", "C5"})
        for key, ids in (("C3", ["E2"]), ("C5", [])):
            detail = bad.details[key]
            self.assertEqual(set(detail), {"required_documents", "actual_documents", "document_ids", "hint"})
            self.assertIs(type(detail["required_documents"]), int)
            self.assertEqual((detail["required_documents"], detail["actual_documents"], detail["document_ids"]),
                             (2, len(ids), ids))
            self.assertIn("date", detail["hint"])
        self.assertEqual(bad.details["C3"]["hint"], bad.details["C5"]["hint"])
        for private in ("E999", "伪造的内容", "核对两份规则", "容量保留至期末", "24小时"):
            self.assertNotIn(private, compact(bad.details))

    def test_implied_document_subject_does_not_become_a_purchase_count(self):
        refs = [self.capacity, {**self.capacity, "id": "E3"}]
        for text in ("两份都写明容量保留至期末。", "两份表述一致，容量保留至期末。"):
            good, bad = prepare_claims(self.ledger, {"text": text, "refs": refs},
                                       {"text": text, "refs": [self.capacity, self.request]})
            self.assertEqual([c["id"] for c in good], ["C1"])
            self.assertEqual(bad.details["C2"]["actual_documents"], 1)
        self.assertEqual([f.unit for f in figures("买两份都需支付，每份10元。")], ["count", "money"])

    def test_a_document_can_report_a_quantity_without_being_a_comparison(self):
        quote = "申领时请提交两份协议"
        key = self.ledger.web({"title": "申请办法", "url": "https://fixture.invalid/rules", "text": quote})
        ok, bad = prepare_claims(self.ledger, claim("办法要求申领时提交两份协议。", quote, key),
                                 claim("办法要求提交三份协议。", quote, key),
                                 claim("两份协议均写明容量保留至期末。", quote, key),
                                 claim("两份协议的截止时间互相冲突。", quote, key))
        self.assertEqual([c["id"] for c in ok], ["C1"])
        self.assertEqual(bad.details["C2"]["required_documents"], 3)
        self.assertEqual(bad.details["C2"]["document_ids"], [key])
        for cid in ("C3", "C4"):
            self.assertEqual(bad.details[cid]["required_documents"], 2)
            self.assertEqual(bad.details[cid]["actual_documents"], 1)


class CostTests(unittest.TestCase):
    def assert_reject(self, code, ledger, expression, inputs, currency="CNY"):
        before = len(ledger.calculations)
        with self.assertRaises(EvidenceError) as caught:
            ledger.compute(expression, currency, inputs)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn("PRIVATE", str(caught.exception) + caught.exception.path)
        self.assertEqual(before, len(ledger.calculations))

    def test_c01_original_unit_and_prices(self):
        for terms, expected in (("首月1元，之后每月25元，按三个月算", "51"), ("不自动续费，单月10元", "10")):
            ledger = Ledger(terms, [], [], "normal")
            inputs = {"p": source(10, terms)} if expected == "10" else {
                "p": source(1, terms), "q": source(25, terms), "m": source(3, terms, "months")}
            result = ledger.compute("p" if expected == "10" else "p+q*(m-1)", "CNY", inputs)
            self.assertEqual(result["value"], expected)
            self.assertFalse(result["currency_verified"])
            self.assertEqual(result["display_unit"], "元")
            ok, bad = prepare_claims(ledger, *[
                claim(expected + unit, terms, calculation="K1") for unit in ("元", "人民币", "美元")])
            self.assertEqual(len(ok), 1)
            self.assertEqual(bad.codes, {"C2": "currency_mismatch", "C3": "currency_mismatch"})

    def test_c01_promotion_and_minimum_do_not_set_user_months(self):
        for clause in ("优惠期3个月", "前3个月免费", "最低付费3个月", "至少使用3个月"):
            ledger = Ledger(clause + "，月费10元", [], [], "normal")
            self.assert_reject("unit_mismatch", ledger, "m*p",
                               {"m": source(3, "3个月", "months"), "p": source(10, "10元")})

    def test_c02_team_assumptions_reconfirmation_and_stale_k(self):
        terms = "三席，每席年费96美元，每个新团队18美元"
        first = Ledger(terms, [], [], "normal")
        inputs = {"seats": source(3, terms, "count"), "p": source(96, terms)}
        self.assertEqual(first.compute("seats*p", "USD", inputs)["value"], "288")
        inputs.update(fee=source(18, terms), n={"value": "1", "unit": "count", "assumption": "1个团队"})
        expression = "seats*p+fee*n"
        self.assertEqual(first.compute(expression, "USD", inputs)["value"], "306")
        ok, bad = prepare_claims(first, claim("合计306美元", terms, calculation="K2"),
                                 claim("若开通1个团队，合计306美元", terms, calculation="K2"))
        self.assertEqual(bad.codes, {"C1": "missing_assumption"})
        for code in ("SUPPORTED", "CONDITIONAL"):
            answer = compact({"verdicts": [{"id": "C2", "verdict": code}], "missing": [], "retry": False})
            self.assertEqual(bool(adjudicate(ok, answer)[0]), code == "CONDITIONAL")
        now = Ledger(correction("1个团队", "2个团队"), [], [{"message": terms}], "correction")
        old = claim("若开通1个团队，合计306美元", terms, "E2", "K2")
        self.assertEqual(prepare_claims(now, old)[1].codes, {"C1": "stale_reference"})
        for i in ("seats", "p", "fee"):
            inputs[i]["id"] = "E2"
        inputs["n"] = source(2, "新值 2个团队", "count")
        self.assertEqual(now.compute(expression, "USD", inputs)["value"], "324")

    def test_c03_equal_prices_and_independent_fields(self):
        terms = "月费25元，开通费25元"
        ledger = Ledger(correction("每月25元", "每月30元"), [], [{"message": terms}], "correction")
        self.assert_reject("superseded_input", ledger, "p", {"p": source(25, "月费25元", key="E2")})
        self.assert_reject("superseded_input", ledger, "p", {"p": source(25, "原值 每月25元")})
        trace = ledger.compute("a+p", "CNY", {"a": source(25, "开通费25元", key="E2"),
                                               "p": source(30, "每月30元")})
        self.assertEqual(trace["value"], "55")
        self.assertEqual(trace["inputs"]["a"]["offset"], terms.rindex("25"))
        self.assertEqual(trace["inputs"]["a"]["version"], ledger.records["E2"]["version"])
        ledger.web({"url": "https://fixture.invalid", "title": "附加", "text": "新内容"})
        self.assertGreater(ledger.version, trace["ledger_version"])
        ok, bad = prepare_claims(ledger, claim("首月合计55元", "开通费25元", "E2", "K1"),
                                 claim("月费25元", terms, "E2"), claim("开通费25元", terms, "E2"))
        self.assertEqual([c["id"] for c in ok], ["C1", "C3"])
        self.assertEqual(bad.codes, {"C2": "superseded_input"})

    def test_c03_unlocated_correction_blocks_both_candidates_and_new_value(self):
        terms = "月费25元，开通费25元，独立套餐50元"
        ledger = Ledger(correction("25", "30"), [], [{"message": terms}], "correction")
        for quote in ("月费25元", "开通费25元"):
            self.assert_reject("ambiguous_correction", ledger, "p", {"p": source(25, quote, key="E2")})
        self.assert_reject("ambiguous_correction", ledger, "p", {"p": source(30, "新值 30")})
        self.assertEqual(ledger.compute("p", "CNY", {"p": source(50, "50元", key="E2")})["value"], "50")
        self.assertEqual([item["code"] for item in ledger.records["E2"]["corrections"]],
                         ["ambiguous_correction", "ambiguous_correction"])

    def test_c03_later_user_clarification_preserves_the_other_fee(self):
        history = [{"message": "配送费25元，制卡费25元"},
                   {"message": correction("25", "30"), "mode": "correction"}]
        ledger = Ledger(correction("制卡费 25元", "制卡费 30元"), [], history, "correction")
        self.assert_reject("superseded_input", ledger, "p", {"p": source(25, "制卡费25元", key="E2")})
        self.assert_reject("ambiguous_input", ledger, "p", {"p": source(25, "25元", key="E2")})
        result = ledger.compute("a+b", "CNY", {"a": source(25, "配送费25元", key="E2"),
                                               "b": source(30, "制卡费 30元")})
        self.assertEqual(result["value"], "55")

    def test_c04_bind_amount_not_just_set_of_numbers(self):
        terms = "月费10人民币，按3个月算"
        ledger = Ledger(terms, [], [], "normal")
        trace = ledger.compute("p*m", "CNY", {"p": source(10, terms), "m": source(3, terms, "months")})
        self.assertTrue(trace["currency_verified"])
        rows = ["3个月合计30人民币", "每月10人民币，3个月合计30人民币", "30个月合计3人民币",
                "3个月合计30美元", "每月30人民币，合计10人民币", "30人民币，另10人民币", "合计30个月"]
        ok, bad = prepare_claims(ledger, *(claim(t, terms, calculation="K1") for t in rows))
        self.assertEqual([c["text"] for c in ok], rows[:2])
        self.assertEqual(bad, ["C3", "C4", "C5", "C6", "C7"])
        self.assertEqual(bad.codes["C4"], "currency_mismatch")
        self.assert_reject("unit_mismatch", ledger, "p", {"p": source(3, terms)})
        self.assert_reject("currency_mismatch", ledger, "p", {"p": source(10, terms)}, "USD")

    def test_c04_no_cropped_number_or_currency_substitution(self):
        terms = "月费125元，开通费25美元"
        ledger = Ledger(terms, [], [], "normal")
        self.assert_reject("amount_mismatch", ledger, "p", {"p": source(25, "25元")})
        self.assert_reject("currency_mismatch", ledger, "p", {"p": source(25, "开通费25美元")})
        self.assert_reject("currency_mismatch", ledger, "p", {"p": source(125, "月费125元")})
        self.assertFalse(prepare_claims(ledger, claim("月费125美元", terms))[0])
        self.assertTrue(prepare_claims(ledger, claim("月费125元", terms))[0])
        self.assert_reject("currency_mismatch", Ledger("香港价格25元", [], [], "normal"),
                           "p", {"p": source(25, "25元")})

    def test_c05_names_input_counts_and_exact_source_choice(self):
        ledger = Ledger("月费10元，三个月", [], [], "normal")
        items = {f"v{i}": source(10, "10元") for i in range(16)}
        self.assertEqual(ledger.compute("+".join(items), "CNY", items)["value"], "160")
        for rows in ({}, {**items, "more": source(10, "10元")}):
            self.assert_reject("missing_input", ledger, "p", rows)
        for price in ("1e1", 10, True, "10.0000001"):
            self.assert_reject("invalid_input", ledger, "p", {"p": source(price, "10元") | {"value": price}})
        for name in ("0PRIVATE", "PRIVATE" * 5):
            self.assert_reject("invalid_input", ledger, "p", {name: source(10, "10元")})
        self.assert_reject("invalid_quote", ledger, "p", {"p": source(10, "PRIVATE")})
        self.assert_reject("invalid_expression", ledger, "q", {"p": source(10, "10元")})
        self.assert_reject("invalid_expression", ledger, "p", {"p": source(10, "10元"), "q": source(10, "10元")})
        self.assert_reject("missing_input", ledger, "p", {"p": {"value": "10", "unit": "money"}})
        self.assert_reject("invalid_input", ledger, "p", {"p": source(10, "10元", assumption="10")})
        self.assert_reject("invalid_input", ledger, "p*m", {"p": source(10, "10元"),
                           "m": source(3, "三个月", "months", assumption="三个月")})
        self.assert_reject("invalid_input", ledger, "p*m", {"p": source(10, "10元"),
                           "m": {"unit": "months", "value": "3", "assumption": "按4个月算"}})


class ReviewTests(unittest.TestCase):
    def test_r02_claim_and_reference_limits_and_invalid_siblings(self):
        ledger = Ledger("文" * 601, [], [], "normal")
        valid = claim("结" * 650, "文" * 600)
        refs = valid["refs"]
        items, bad = prepare_claims(ledger, valid, {**valid, "refs": refs * 10}, {**valid, "refs": refs * 11},
                                    claim("超" * 651, "文"), claim("过长", "文" * 601), claim("错引", "错"),
                                    claim("伪造", "文", calculation="K1"))
        self.assertEqual(len(items), 2)
        self.assertEqual(bad, ["C3", "C4", "C5", "C6", "C7"])
        with self.assertRaises(EvidenceError):
            prepare_claims(ledger)

    def test_r05_audit_structure_and_missing_decision(self):
        items = [{"id": "C1", "text": "条款"}, {"id": "G1", "text": "核对"}]
        row = {"id": "C1", "verdict": "SUPPORTED"}
        base = {"verdicts": [row], "missing": [], "retry": False}
        claims, gaps, failed, _, _ = adjudicate(items, compact(base))
        self.assertEqual(len(claims), 1)
        self.assertFalse(gaps)
        self.assertEqual(failed[0]["issue"], "NO_VERDICT")
        for invalid in ([row, row], [dict(row, id=[])], [dict(row, id="C9")], [dict(row, verdict={})],
                        [dict(row, need=[])], [dict(row, answer="无依据")], [dict(row, opposing_refs=[])]):
            with self.assertRaises(ValueError):
                adjudicate(items, compact(dict(base, verdicts=invalid)))
        for content in ('{"verdicts":[],"missing":[],"retry":false,"retry":true}', None,
                        compact(dict(base, retry=1)), compact(dict(base, missing=[" "]))):
            with self.assertRaises(ValueError):
                adjudicate(items, content)


if __name__ == "__main__":
    unittest.main()
