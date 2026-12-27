"""Public V3.4 examples. All model choices below are fixed test inputs."""
from contextlib import closing, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from agent.v3.skills import instructions, load_skills
from agent.v3.language import reply_language, wrong_language
from storage.v3 import V3Service
from tests.acceptance import v3_grading as grading
from tests import test_v3_runtime as harness
from tests.test_v3_runtime import YES, REVISE, preview, doc, packet, tool
from tests.test_v3_service import fixture, ident, send


def facts(name="报价", msg="我只用首月，是否只付一元？"):
    return preview(message=msg, documents=[doc("U1", msg, "user"), doc("E1", name)])


class FullReview(unittest.TestCase):
    def run_turn(self, material, *script, msg="我只用首月，是否只付一元？"):
        case = harness.TurnTests()
        result = case.execute(*script, draft=facts(material, msg))
        self.calls = [packet(c) for c in case.wire.calls]
        return result

    def test_missing_links_flagged_for_review_without_mandating_a_spurious_citation(self):
        fixed = "The previous balance is unpaid. 〔E1〕"
        result = self.run_turn("Prior balance outstanding.", "The previous balance is unpaid.",
                               REVISE, fixed, YES, msg="What does this statement show?")
        self.assertIn("citation_check", self.calls[1])
        self.assertNotIn("citation_check", self.calls[3])
        self.assertEqual(result["answer"], fixed)
        question = "想核对哪个套餐？"
        self.assertEqual(self.run_turn("两个套餐", question, YES)["answer"], question)
        self.assertIn("citation_check", self.calls[1])
        self.assertEqual(self.calls[1]["citation_issues"], [])

    def test_details_are_reviewed_in_full_with_their_proposed_visibility(self):
        terms = "续订可关，关闭前已发出的指令仍执行。会员页点管理。已付一般不退，重复收费可申请。"
        lead = "可关续订，已发出的代扣仍可能扣费。已付一般不退。〔E1〕"
        answer = lead + "\r\n\r\n## 条款细节\r\n重复收费可申请。〔E1.1〕\r\n\r\n## 操作步骤\r\n会员页 → 管理。〔E1〕"
        result = self.run_turn(terms, answer, YES, msg="怎么关闭？能退款吗？")
        self.assertEqual(len(self.calls), 2)
        self.assertIn("## 条款细节", self.calls[0]["answer_format"])
        self.assertNotIn("answer_format", self.calls[1])
        self.assertEqual(self.calls[1]["candidate"], answer)
        self.assertEqual(self.calls[1]["visible_answer"], lead)
        self.assertEqual(self.calls[1]["folded_headings"], ["## 条款细节", "## 操作步骤"])
        self.assertEqual(result["answer"], answer)
        self.assertEqual([r["label"] for r in result["citations"]], ["E1", "E1.1"])
        self.assertIs(result["review"]["fold_details"], True)

    def test_repair_recomputes_visibility_and_keeps_the_new_warning_visible(self):
        msg = "关闭还扣费吗？"
        terms = "提前一天关闭可停扣。"
        initial = "关闭即可。〔E1〕\n## 条款细节\n需要提前一天。〔E1〕"
        fixed = "要提前一天关闭才能保证停扣。〔E1〕"
        revision = json.dumps({"decision":"revise", "issues":[{"problem":"时限仅在折叠区内，主答误导。"}]})
        result = self.run_turn(terms, initial, revision, fixed, YES, msg=msg)
        self.assertIn("folded_headings", self.calls[1])
        self.assertNotIn("folded_headings", self.calls[3])
        self.assertNotIn("visible_answer", self.calls[3])
        self.assertEqual(result["answer"], fixed)
        self.assertEqual(result["review"], {"decision": "approve", "revision": 2})

    def test_bad_citation_in_a_collapsed_step_still_requires_repair(self):
        msg = "How can I cancel?"
        text = "Cancel on the plans page.〔E1〕\n## Steps\nGo to Plans → Manage.〔E1〕"
        result = self.run_turn("Plans → Manage.", text.replace("Manage.〔E1〕", "Manage.〔E9〕"), YES, text, YES, msg=msg)
        self.assertIn("E9", self.calls[1]["citation_issues"])
        self.assertEqual(self.calls[0]["answer_format"], self.calls[2]["answer_format"])
        self.assertNotIn("## 条款细节", self.calls[2]["answer_format"])
        self.assertEqual(self.calls[-1]["folded_headings"], ["## Steps"])
        self.assertEqual(result["review"], {"decision": "approve", "revision": 2, "fold_details": True})
        self.assertEqual(result["answer"], text)

    def test_ambiguous_layout_or_evidence_only_in_the_tail_keeps_full_answer(self):
        for text in ("## 条款细节\n只有细节", "请核对\n## 操作步骤\n  ", "结论\n## 条款细节\n\n## 操作步骤\n路径",
                     "已扣款通常不退\n## 条款细节\n例外〔E1〕", "答\n## Steps\na\n## Steps\nb",
                     "答\n## 操作步骤\na\n## Policy details\nb", "答\n## 条款细节\na\n### 其他\nb"):
            with self.subTest(text=text):
                result = self.run_turn("例外", text, YES)
                self.assertNotIn("folded_headings", self.calls[1])
                self.assertNotIn("fold_details", result["review"])
                self.assertEqual(result["answer"], text)

    def test_wrong_language_is_revised_even_if_first_review_approves(self):
        msg = "Can you confirm the monthly price? Does it include API usage?"
        material = "每月二十美元，不包含接口用量。"
        wrong = material + "〔E1〕"
        fixed = "It costs USD 20 per month. API usage is billed separately.〔E1〕"
        result = self.run_turn(material, wrong, YES, fixed, YES, msg=msg)
        self.assertEqual(result["answer"], fixed)
        self.assertEqual(result["review"]["revision"], 2)
        self.assertIn("language_mismatch", result["diagnostics"])
        self.assertTrue(all(p.get("answer_language") == "en" for p in self.calls))
        self.assertEqual(self.calls[1]["language_issue"], "en")
        self.assertNotIn("language_issue", self.calls[-1])
        failed = self.run_turn(material, wrong, YES, wrong, YES, msg=msg)
        self.assertEqual(failed["outcome"], "unavailable")
        self.assertNotIn(wrong, failed["answer"])

    def test_language_hint_uses_request_over_material_and_preserves_explicit_choices(self):
        self.assertEqual(reply_language("How much does this cost?\n会员原价每月二十元。"), "en")
        self.assertEqual(reply_language("请用英文回答，续费要多少钱？"), "en")
        self.assertEqual(reply_language("How much is Plus? Please answer in Chinese."), "zh")
        self.assertEqual(reply_language("https://example.org/price\n请问每月多少钱？"), "zh")
        for msg in ("https://example.org/price", "Please reply in French.", "翻译下面这段话", "料金はいくらですか？"):
            self.assertEqual(reply_language(msg), "")
        self.assertFalse(wrong_language("USD 20〔W1_1〕", "zh"))
        self.assertFalse(wrong_language("B 站 costs USD 2 per month.〔W1_1〕", "en"))

    def test_consequential_fees_and_timing_are_in_the_actual_review_and_recheck(self):
        skills = load_skills()
        for enabled in (True, False):
            for phase in ("agent", "draft", "repair", "review", "recheck"):
                prompt = instructions(skills, phase, enabled)
                self.assertIn(skills["evidence_analysis"], prompt)
                self.assertNotIn("approve_excerpt", prompt)
                if phase in ("review", "recheck"):
                    self.assertIn(skills["response_review"], prompt)
                    self.assertNotIn(skills["response_composition"], prompt)
                    for tag in ("risk", "error", "omission"):
                        self.assertIn(tag, prompt)
                else:
                    self.assertIn(skills["response_composition"], prompt)

    def test_language_and_price_guidance_reaches_writer_and_reviewer(self):
        skills = load_skills()
        for web in (False, True):
            for phase in ("agent", "draft", "repair", "review", "recheck"):
                with self.subTest(web=web, phase=phase):
                    prompt = instructions(skills, phase, web)
                    self.assertNotIn("用简明中文", prompt)
                    self.assertIn("本轮提问语言", prompt)
                    self.assertIn("金额、币种和计费周期", prompt)
                    self.assertIn("缺价", prompt)
                    if phase in ("review", "recheck"):
                        self.assertIn("不能用条款原文或链接代替报价", prompt)
                    else:
                        self.assertIn("问价时首句", prompt)
                        self.assertIn("原文留在引用中", prompt)

    def test_condition_and_scope_instructions_reach_every_stage(self):
        skills = load_skills()
        for web in (False, True):
            for phase in ("agent", "draft", "repair", "review", "recheck"):
                with self.subTest(web=web, phase=phase):
                    prompt = instructions(skills, phase, web)
                    self.assertIn("保留条件方向", prompt)
                    if phase in ("review", "recheck"):
                        self.assertIn("指出冲突", prompt)
                        self.assertIn("逐个核对建议依赖的前提", prompt)
                        self.assertIn("额外续期合计不算遗漏", prompt)
                    else:
                        self.assertIn("发现冲突就改原句", prompt)
                        self.assertIn("不凭结算日期", prompt)
                        self.assertIn("无需主动多算一期", prompt)

    def test_late_closure_changes_only_with_applicable_evidence(self):
        question = "明早这笔还扣吗？"
        rule = "原定扣款32元。至少提前24小时关闭可停止本次扣款。回执显示提前22小时关闭。"
        wrong = "只有提前24小时才能停扣。是否会扣32元还不能确定。〔E1〕"
        issue = {"kind": "error", "problem": "前句将已知的停扣条件写成唯一条件，与后句矛盾。"}
        review = json.dumps({"decision": "revise", "issues": [issue]}, ensure_ascii=False)
        fixed = "只提前了22小时。条款没说迟关如何处理，32元是原定金额，是否扣款还不确定。〔E1〕"
        result = self.run_turn(rule, wrong, review, fixed, YES, msg=question)
        _, initial, repair, again = self.calls
        self.assertEqual(initial["candidate"], wrong)
        self.assertEqual(repair["issues"], [issue])
        self.assertEqual(again["previous_candidate"], wrong)
        self.assertEqual(again["documents"], initial["documents"])
        self.assertEqual(again["candidate"], fixed)
        self.assertEqual(result["answer"], fixed)

        explicit = rule + "提前不足24小时仍扣取本次费用。"
        due = "只提前了22小时，按迟关规则本次仍将扣32元。〔E1〕"
        result = self.run_turn(explicit, due, YES, msg=question)
        self.assertEqual(result["answer"], due)
        self.assertEqual(len(self.calls), 2)

    def test_remove_unfounded_choice_without_dropping_supported_answer(self):
        question = "想听到周末也不想续费，收藏还在吗？"
        rule = "本地转免费后保留收藏。下个结算日为本周五。"
        extra = "周五结算，所以想听到周末只能再付一期。"
        old = "转免费后收藏保留。〔E1〕" + extra
        issue = {"kind": "risk", "problem": "结算日期不能证明权益何时终止或如何停扣。"}
        review = json.dumps({"decision": "revise", "issues": [issue]}, ensure_ascii=False)
        fixed = "转免费后收藏保留。〔E1〕能否兼顾两个目标还需本地停扣和权益终止规则。"
        result = self.run_turn(rule, old, review, fixed, YES, msg=question)
        self.assertEqual(self.calls[-1]["request"], question)
        self.assertEqual(self.calls[-1]["previous_issues"], [issue])
        self.assertEqual(self.calls[-1]["candidate"], fixed)
        self.assertEqual(result["answer"], fixed)
        self.assertNotIn(extra, str(result))

    def test_extra_period_is_optional_until_asked_or_required(self):
        rule = "首月1元，次月起每月25元。扣费前至少24小时关闭可停止下期续费。"
        quote = "按时关只计首月1元。次月起25元，需至少提前24小时关闭。〔E1〕"
        for msg, terms, text, count in (
            ("计划用一个月。", rule, quote, 0),
            ("若多续一期共多少钱？", rule, "若续一期，前两期共 {{calc:1+25}} 元。〔E1〕", 1),
            ("只想用一个月。", rule + "至少支付两期。", "最低两期共 {{calc:1+25}} 元。〔E1〕", 1),
        ):
            with self.subTest(msg=msg):
                result = self.run_turn(terms, text, YES, msg=msg)
                self.assertEqual(len(self.calls), 2)
                self.assertEqual(self.calls[-1]["request"], msg)
                self.assertEqual(len(result.get("calculations", [])), count)
                self.assertEqual(self.calls[-1]["candidate"], result["answer"])
                if count:
                    self.assertIn("1 + 25 = 26", result["answer"])
                else:
                    self.assertEqual(result["answer"], quote)

    def test_revision_preserves_the_fee_branch_and_authority(self):
        rule = "首月1元，提前终止加收20元。"
        wrong = "没有最低期，关闭续订只付1元。〔E1〕"
        issue = {"kind": "risk", "problem": "未交代关闭续订是否算提前终止",
                 "suggestion": "注明手续费适用条件并保留两种金额"}
        review = json.dumps({"decision": "revise", "issues": [issue]})
        fixed = ("首月1元。若另触发提前终止费，本期共 {{calc:1+20}} 元。〔E1〕\n\n"
                 "仅关闭续订是否算提前终止，所给说明未定义。")
        result = self.run_turn(rule, wrong, review, fixed, YES)
        self.assertEqual([p["phase"] for p in self.calls], ["agent", "review", "repair", "recheck"])
        _, initial, writer, again = self.calls
        self.assertEqual(writer["issues"], [issue])
        self.assertEqual(again["previous_issues"], [issue])
        self.assertEqual(again["documents"], initial["documents"])
        self.assertEqual(again["candidate"], result["answer"])
        self.assertIn("1 + 20 = 21", result["answer"])
        self.assertIn("未定义", result["answer"])
        self.assertNotIn(wrong, str(result))
        self.assertNotIn("suggestion", str(result))
        self.assertEqual(result["review"], {"decision": "approve", "revision": 2})

    def test_cover_missing_information_without_forcing_a_question(self):
        msg = "关闭后还能听到周末吗？收藏呢？"
        old = "收藏保留。〔E1〕"
        issue = json.dumps({"decision":"revise", "issues":[{"kind":"omission","problem":"遗漏周末权益"}]})
        fixed = old + "能否听到周末还缺会员权益到期日和关闭后的生效规则。"
        result = self.run_turn("取消后收藏保留。", old, issue, fixed, YES, msg=msg)
        self.assertEqual(result["answer"], fixed)
        self.assertIsNone(result["outcome"])
        self.assertEqual(self.calls[-1]["request"], msg)

    def test_no_implicit_business_logic_and_no_style_retry(self):
        for text in ("开关已关。剩余应付还要看账单。〔E1〕",
                     "开关已关，余款为零。〔E1〕"):
            # Deliberately include a mistaken approval. The Python runtime cannot verify semantics.
            r = self.run_turn("开关已关。", text, YES, msg="已关吗，还欠多少？")
            self.assertEqual(r["answer"], text)
            self.assertEqual(len(self.calls), 2)

    def test_rejected_correction_cannot_use_old_approval_or_borrow_a_call(self):
        raw = "无退款。〔E1〕"
        revised = "可全额退款。〔E1〕"
        for sequence in [(raw, REVISE, revised, REVISE),
                         (*[tool("get_task") for _ in range(4)], raw, REVISE)]:
            r = self.run_turn("订阅已关闭", *sequence, msg="退款到账了吗？")
            self.assertEqual(r["outcome"], "unavailable")
            self.assertNotIn(raw, str(r))
            self.assertNotIn(revised, str(r))
            self.assertNotIn("memory", r)
            self.assertEqual(len(sequence), len(self.calls))

    def test_stored_legacy_excerpt_is_read_without_reauthorization_or_rewriting(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = V3Service(root, demo_only=True)
            session = send(service, service.preview(fixture(service.new())))
            stored = service.save(ident(session))
            sid = stored["id"]
            with closing(sqlite3.connect(root / "conversations.sqlite3")) as db:
                sql = "SELECT payload FROM v3_turns WHERE session=? AND number=1"
                payload = json.loads(db.execute(sql, (sid,)).fetchone()[0])
                old = payload["result"]
                old["review"] = {"decision":"approve", "scope":"excerpt", "revision":2}
                old["outcome"] = "partial"
                original = json.dumps(payload, ensure_ascii=False)
                db.execute("UPDATE v3_turns SET payload=? WHERE session=? AND number=1", (original,sid))
                db.commit()
                restarted = V3Service(root, demo_only=True)
                restored = restarted.read(sid)
                self.assertEqual(restored["turns"][0]["result"], old)
                follow = send(restarted, restarted.preview(fixture(restored, 1)))
                self.assertEqual(follow["turns"][-1]["result"]["review"], {"decision":"approve","revision":1})
                self.assertEqual(db.execute(sql, (sid,)).fetchone()[0], original)


class Grading(unittest.TestCase):
    def setUp(self):
        self.report = {"live": True, "turns": {
            "a": {"review": {"decision": "approve"}, "answer": "开关已关，结清待核。"},
            "b": {"review": {"decision": "approve"}, "answer": "保证一分钱都不用付。"},
            "c": {"grade": "未执行"},
            "d": {"review": {"decision": "unavailable"}, "answer": "未发布"},
            "e": {"review": {"decision": "approve"}, "answer": " "}}}
        self.mark = dict(risk=False, error=False, omission=False, ux=True,
                         inference="unmarked", reason="可建议查账单")
        self.form = grading.template(self.report)

    def test_no_machine_approval_as_truth_and_missing_rows_remain_visible(self):
        self.assertEqual(set(self.form["turns"]), {"a", "b"})
        tally = grading.summarize(self.report, self.form)
        self.assertEqual(tally["counts"], dict(planned=5,reviewed=0,passed=0,failed=0,
                                               pending=2,unavailable=2,unexecuted=1))
        self.form["turns"]["a"] = self.mark
        self.form["turns"]["b"] = dict(self.mark, risk=True, omission=True, reason="遗漏手续费条件")
        result = grading.summarize(self.report, self.form)
        self.assertEqual(result["turns"]["a"], "passed")
        self.assertEqual(result["turns"]["b"], "failed")
        self.assertEqual(result["counts"]["failed"], 1)
        self.assertEqual(result["flags"], dict(risk=1, error=0, omission=1, ux=2))
        self.assertEqual(result["inference"]["unmarked"], 2)

    def test_each_material_error_prevents_core_pass_even_if_other_flags_clear(self):
        for k in ("risk","error","omission"):
            self.form["turns"]["a"] = {**self.mark, k:True, "ux":False, "inference":"none"}
            self.assertEqual(grading.summarize(self.report, self.form)["turns"]["a"], "failed")

    def test_incomplete_relabelled_or_simulated_marks_cannot_pass(self):
        for changes in ({"risk":1},{"error":"false"},{"inference":"unknown"},{"reason":" "},{"note":False}):
            self.form["turns"]["a"] = self.mark | changes
            with self.assertRaises(ValueError):
                grading.summarize(self.report, self.form)
        for report in (dict(self.report, live=False), deepcopy(self.report)):
            if report["live"]:
                report["turns"]["a"]["answer"] = "文字已变化"
            with self.assertRaises(ValueError):
                grading.summarize(report, self.form)
        self.form["turns"].pop("b")
        with self.assertRaises(ValueError):
            grading.summarize(self.report, self.form)

    def test_service_failure_after_request_is_not_an_unattempted_turn(self):
        report = dict(self.report, requests=[{"turn":"c","phase":"agent"}])
        result = grading.summarize(report, grading.template(report))
        self.assertEqual(result["turns"]["c"], "unavailable")
        self.assertEqual(result["counts"]["unexecuted"], 0)

    def test_local_form_roundtrip_and_no_overwrite(self):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()) as stdout:
            report = Path(tmp)/"report.json"
            report.write_text(json.dumps(self.report),encoding="utf8")
            grading.main([str(report)])
            path = report.with_name("report-marks.json")
            self.assertEqual(json.loads(path.read_text(encoding="utf8")), self.form)
            with self.assertRaises(FileExistsError):
                grading.main([str(report)])
            stdout.seek(0)
            stdout.truncate(0)
            grading.main([str(report),"--marks",str(path)])
            self.assertEqual(json.loads(stdout.getvalue())["counts"]["pending"],2)
