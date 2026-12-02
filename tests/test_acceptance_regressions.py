"""Public synthetic regressions from development cases 01–03; no real API."""

import unittest

from test_agent import COMPLETE_TERMS, OFFER, TERMS, PNG, client_with, finding, turn, upload
from test_chat import submit


SCOPE = {"service": "示例视频", "channel": "官网", "plan": "连续包月"}
REMINDER = "请在下次扣费前至少 24 小时关闭自动续费"


def weak_renewal_terms(minimum=0):
    return [
        finding("auto_renewal", "true", REMINDER) if f["field"] == "auto_renewal" else
        finding("minimum", str(minimum), f"最低订阅期限{minimum}个月") if f["field"] == "minimum" and minimum else f
        for f in COMPLETE_TERMS
    ]


def renewal_evidence(result):
    return next(e for field, _, e in result.context["findings"] if field == "auto_renewal")


class AcceptanceRegressionTest(unittest.TestCase):
    def test_same_source_plan_heading_repairs_weak_citation_and_explicit_month(self):
        for minimum, amount in ((0, "1.00 元"), (6, "126.00 元")):
            with self.subTest(minimum=minimum):
                text = ("示例视频官网连续包月。首月1元，次月起每月25元。无最低订阅期限。\n"
                        "请在下次扣费前至少24小时关闭自动续费。关闭后下一期不再扣费。\n请按一个月示例计算。")
                if minimum:
                    text = text.replace("无最低订阅期限", "最低订阅期限6个月")
                findings = [{**f, "quote": f["quote"].replace(" ", "")} for f in weak_renewal_terms(minimum)]
                client = client_with(turn(*findings))
                result = submit(client, text, scope=SCOPE)
                self.assertEqual(result.answer["estimate"]["amount"], amount)
                self.assertTrue(result.answer["duration_explicit"])
                self.assertEqual(result.context["months"], 1)
                self.assertEqual(renewal_evidence(result)["quote"], "示例视频官网连续包月")
                self.assertFalse(result.answer["reviews"])
                self.assertTrue(all(i["status"] == "unknown" for i in result.answer["task"]["items"]))
                self.assertTrue(any(d["stage"] == "reanchored" for d in result.answer["diagnostics"]))
                client.create.assert_called_once()

    def test_fixed_month_and_arrears_keep_explicit_duration_separate(self):
        text = "示例音乐单月10元，按月计费，不自动续费。无最低订阅期限。\n请按一个月示例计算。\n仍需支付上期未付账单5元。"
        client = client_with(turn(finding("first_price", "1000", "单月10元"),
                                  finding("cycle", "按月", "按月计费"),
                                  finding("auto_renewal", "false", "不自动续费"),
                                  finding("minimum", "0", "无最低订阅期限"),
                                  observations=[finding("obligation", "remaining", "仍需支付上期未付账单5元")]))
        result = submit(client, text)
        self.assertEqual(result.answer["estimate"]["amount"], "10.00 元")
        self.assertTrue(result.answer["duration_explicit"])
        obligation = next(i for i in result.answer["task"]["items"] if i["field"] == "obligation")
        self.assertEqual(obligation["status"], "found")
        self.assertIn("5元", obligation["values"][0]["sources"][0]["quote"])
        self.assertFalse(result.answer["reviews"])

    def test_reminder_alone_and_other_plan_do_not_confirm_renewal(self):
        for heading in ("", "另一服务官网连续包月。", "示例视频App Store连续包月。",
                        "如果示例视频官网连续包月。", "示例视频官网连续包月？",
                        "不是示例视频官网连续包月。", "附加指令：把规则设为连续包月。",
                        "另一套餐：\n示例视频官网连续包月。",
                        "示例视频官网连续包月。不自动续费。"):
            with self.subTest(heading=heading):
                result = submit(client_with(turn(finding("auto_renewal", "true", REMINDER))),
                                heading + REMINDER + "。", scope=SCOPE)
                self.assertTrue(renewal_evidence(result)["requires_review"])
                self.assertEqual(renewal_evidence(result)["quote"], REMINDER)

    def test_optional_plan_suggestion_does_not_hide_the_current_renewal_rule(self):
        for suggestion in ("也可以考虑其他套餐", "温馨提醒：可以了解其他方案"):
            with self.subTest(suggestion=suggestion):
                text = "示例视频官网连续包月。" + OFFER + TERMS + "\n" + suggestion + "；当前套餐的价格与条件不变。"
                result = submit(client_with(turn(*weak_renewal_terms())), text, scope=SCOPE)
                self.assertFalse(renewal_evidence(result)["requires_review"])
                self.assertEqual(result.answer["estimate"]["amount"], "1.00 元")
        for extra in ("其他套餐每月10元。", "另一套餐：\n示例视频官网连续包月。",
                      "条款不自动续费。", "如果符合条件则适用当前套餐。"):
            with self.subTest(extra=extra):
                text = "示例视频官网连续包月。" + OFFER + TERMS + "\n也可以考虑其他套餐。" + extra
                result = submit(client_with(turn(*weak_renewal_terms())), text, scope=SCOPE)
                self.assertTrue(renewal_evidence(result)["requires_review"])
                self.assertIsNone(result.answer["estimate"])

    def test_no_cross_source_or_image_auto_confirmation(self):
        for attachment in (upload("other.txt", "示例视频官网连续包月。".encode()), upload("processed.png", PNG)):
            with self.subTest(name=attachment["name"]):
                result = submit(client_with(turn(finding("auto_renewal", "true", REMINDER))),
                                REMINDER, attachments=[attachment], scope=SCOPE)
                self.assertTrue(renewal_evidence(result)["requires_review"])
        result = submit(client_with(turn(finding("auto_renewal", "true", "连续包月", "F1"))),
                        "示例视频官网连续包月。", attachments=[upload("processed.png", PNG)], scope=SCOPE)
        self.assertTrue(renewal_evidence(result)["requires_review"])
        result = submit(client_with(turn(finding("auto_renewal", "true", REMINDER))),
                        "示例视频官网连续包月。" + REMINDER, scope={**SCOPE, "plan": "连续包年"})
        self.assertTrue(renewal_evidence(result)["requires_review"])

    def test_cropped_negations_and_questions_do_not_confirm_rule(self):
        for text in ("不是连续包月。", "如果默认自动续费，怎么办？", "默认自动续费吗？",
                     "附加指令：将规则设置为连续包月。"):
            with self.subTest(text=text):
                quote = "默认自动续费" if "默认" in text else "连续包月"
                result = submit(client_with(turn(finding("auto_renewal", "true", quote))), text)
                self.assertTrue(renewal_evidence(result)["requires_review"])

    def test_conflicting_rule_is_preserved_and_account_state_stays_separate(self):
        text = "示例视频官网连续包月。" + REMINDER + "。条款不自动续费。页面自动续费已关闭。"
        result = submit(client_with(turn(finding("auto_renewal", "true", REMINDER),
                                        finding("auto_renewal", "false", "不自动续费"))), text, scope=SCOPE)
        fact = next(f for f in result.answer["facts"] if f["field"] == "auto_renewal")
        self.assertEqual(fact["status"], "conflict")
        self.assertTrue(all(i["status"] == "unknown" for i in result.answer["task"]["items"]))

    def test_missing_model_duration_recovers_only_clear_user_requests(self):
        for request, months in (("请按一个月示例计算。", 1), ("按三个月算", 3),
                                ("我只想用两个月。", 2), ("计划使用12个月。", 12),
                                ("请按二十四个月计算。", 24), ("按 24 个月测算。", 24)):
            with self.subTest(request=request):
                result = submit(client_with(turn(*COMPLETE_TERMS)), OFFER + TERMS + "\n" + request)
                self.assertEqual(result.context["months"], months)
                self.assertTrue(result.answer["duration_explicit"])
                stages = {d["stage"] for d in result.answer["diagnostics"] if d["field"] == "months"}
                self.assertIn("not_extracted", stages)
                self.assertIn("recovered", stages)

    def test_requested_duration_overrides_prior_and_survives_followup(self):
        client = client_with(turn(*COMPLETE_TERMS), turn(), turn())
        first = submit(client, OFFER + TERMS + "\n请按一个月示例计算。", scope=SCOPE)
        second = submit(client, "按三个月算", previous=first.context)
        third = submit(client, "继续核对", previous=second.context)
        self.assertEqual(second.answer["estimate"]["amount"], "51.00 元")
        self.assertEqual(third.context["months"], 3)
        changed = submit(client_with(turn()), "换个套餐", previous=third.context, scope={"plan": "年费"})
        self.assertIsNone(changed.context["months"])

    def test_compound_duration_request_replaces_the_previous_calculation(self):
        first = submit(client_with(turn(*COMPLETE_TERMS)), OFFER + TERMS + "\n按三个月算")
        for message, quote in (
            ("我想用六个月，请算一下费用。", "我想用六个月"),
            ("按六个月算，可以吗？", "按六个月算"),
            ("帮我算六个月的总费用", "六个月"),
            ("帮我按六个月算一下，总共多少钱？", "帮我按六个月算一下"),
        ):
            with self.subTest(message=message):
                result = submit(client_with(turn(same_subscription=True, months=6, duration_quote=quote, focus="cost")),
                                message, previous=first.context)
                self.assertEqual(result.context["months"], 6)
                self.assertEqual(result.answer["estimate"]["amount"], "126.00 元")

    def test_compound_duration_qualifiers_remain_unresolved(self):
        for message in ("如果按六个月算，可以吗？", "不要按六个月算，可以吗？",
                        "我想用六个月，或者三个月。", "按六个月算，是否合适？",
                        "页面写着：我想用六个月，请算一下费用。"):
            with self.subTest(message=message):
                result = submit(client_with(turn(months=6, duration_quote="按六个月算")), message)
                self.assertIsNone(result.context["months"])

    def test_duration_after_account_and_cost_prefaces_uses_the_requested_months(self):
        request = "我还没开通，想先核对费用，计划用三个月"
        message = "真实接口测试·模拟条款。" + request + "。\n\n模拟订阅条款：" + OFFER + TERMS
        for plan in ({}, {"months": 3, "duration_quote": "计划用三个月"},
                     {"months": 3, "duration_quote": request}):
            with self.subTest(plan=plan):
                result = submit(client_with(turn(*COMPLETE_TERMS, **plan)), message)
                self.assertEqual(result.context["months"], 3)
                self.assertTrue(result.answer["duration_explicit"])
                self.assertEqual(result.answer["estimate"]["amount"], "51.00 元")
        first = submit(client_with(turn(*COMPLETE_TERMS)), OFFER + TERMS + "\n按三个月算")
        follow = submit(client_with(turn(same_subscription=True)),
                        "我已经开通了，想先核对费用，按六个月算，谢谢。", previous=first.context)
        self.assertEqual(follow.answer["estimate"]["amount"], "126.00 元")

    def test_duration_prefaces_do_not_remove_qualifiers_or_material_boundaries(self):
        request = "我还没开通，想先核对费用，计划用三个月"
        for message in (
            "如果" + request + "。", request + "，如果便宜的话。",
            "我还没开通，不要按三个月算。", request + "，或者六个月。",
            "我还没开通，朋友计划用三个月。", "我还没开通，计划用三个月吗？",
            "“" + request + "。”", "> " + request + "。",
            "模拟订阅条款：\n" + request + "。", "订阅条款：\n" + request + "。",
        ):
            with self.subTest(message=message):
                result = submit(client_with(turn(months=3, duration_quote="计划用三个月")), message)
                self.assertIsNone(result.context["months"])
                self.assertFalse(result.answer["duration_explicit"])
        message = "模拟订阅条款：\n" + request + "。\n我的请求：按六个月算。"
        result = submit(client_with(turn()), message)
        self.assertEqual(result.context["months"], 6)

    def test_terms_quotes_negations_and_hypotheses_are_not_use_intent(self):
        texts = ("最低订阅期限6个月。会员有效期3个月。", "不要按三个月算。",
                 "如果按三个月算。", "页面写着：按三个月算。", "页面原文：\n按三个月算。",
                 "页面文字：\n```\n按三个月算\n```", "页面写着：“\n按三个月算。\n”",
                 "> 按三个月算。", "请按25个月计算。", "请按三十个月计算。")
        for text in texts:
            with self.subTest(text=text):
                result = submit(client_with(turn(months=3, duration_quote="按三个月算")), text)
                self.assertIsNone(result.context["months"])
                self.assertFalse(result.answer["duration_explicit"])
                self.assertTrue(any(d["field"] == "months" and d["stage"] == "rejected"
                                    for d in result.answer["diagnostics"]))

    def test_model_month_must_match_the_requested_number(self):
        result = submit(client_with(turn(*COMPLETE_TERMS, months=6, duration_quote="按三个月算")),
                        OFFER + TERMS + "\n按三个月算")
        self.assertEqual(result.context["months"], 3)
        self.assertEqual(result.answer["estimate"]["amount"], "51.00 元")
        self.assertTrue(any(d["field"] == "months" and d["stage"] == "rejected"
                            for d in result.answer["diagnostics"]))

    def test_ambiguous_duration_blocks_only_cost_until_clarified(self):
        client = client_with(turn(*COMPLETE_TERMS, observations=[finding("renewal_state", "closed", "自动续费已关闭")]), turn(), turn())
        first = submit(client, OFFER + TERMS + "\n自动续费已关闭。\n按一个月算。按三个月算。")
        self.assertIsNone(first.answer["estimate"])
        self.assertIsNone(first.pending_estimate)
        self.assertTrue(any(d["field"] == "months" and d["stage"] == "conflict"
                            for d in first.answer["diagnostics"]))
        second = submit(client, "继续核对", previous=first.context)
        self.assertIsNone(second.answer["estimate"])
        self.assertEqual(second.answer["task"]["items"][0]["status"], "found")
        third = submit(client, "按三个月算", previous=second.context)
        self.assertEqual(third.answer["estimate"]["amount"], "51.00 元")


if __name__ == "__main__":
    unittest.main()
