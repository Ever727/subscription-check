"""Semantic model intent owns duration; source checks own provenance."""

import unittest

from duration import goal_months


class ModelDurationTest(unittest.TestCase):
    def explicit(self, message, months, quote=None, previous=3):
        return goal_months({"duration_intent": "explicit", "months": months,
                            "duration_quote": message if quote is None else quote}, message, previous)

    def test_natural_and_foreign_requests_need_no_enumerated_grammar(self):
        requests = (("如果先订半年，再决定续不续，大概需要准备多少钱？", 6),
                    ("Could you compare what I would pay over the next eighteen months?", 18),
                    ("先看看36个月的总开销，顺便比较下年付方案。", 36),
                    ("我是按三年的使用时间来做预算的。", 36))
        for message, months in requests:
            with self.subTest(message=message):
                self.assertEqual(self.explicit(message, months), (months, False))

    def test_clear_context_intent_controls_inherit_unclear_and_none(self):
        self.assertEqual(goal_months({"duration_intent": "inherit"}, "按刚才的周期继续看", 36), (36, False))
        self.assertEqual(goal_months({"duration_intent": "inherit"}, "继续", None, previous_conflict=True), (None, True))
        self.assertEqual(goal_months({"duration_intent": "unclear"}, "三个月或半年还没决定", 3), (None, True))
        self.assertEqual(goal_months({"duration_intent": "none"}, "先不算费用了，看看取消入口", 3, previous_conflict=True), (None, False))

    def test_days_or_weeks_clear_old_months_without_creating_conflict(self):
        for message in ("我只需要用十天，应该买哪一种？", "How much would four weeks cost?"):
            self.assertEqual(self.explicit(message, None), (None, False))

    def test_new_model_plan_does_not_fall_back_to_regex_or_stale_context(self):
        for plan in ({"duration_intent": "explicit", "months": 6, "duration_quote": "不存在的请求"},
                     {"duration_intent": "explicit", "months": 6, "duration_quote": ""},
                     {"duration_intent": "explicit", "months": None, "duration_quote": ""},
                     {"duration_intent": None}, {"duration_intent": "wrong"}):
            with self.subTest(plan=plan):
                self.assertEqual(goal_months(plan, "按三个月算", 12), (None, True))

    def test_structural_numeric_bounds_are_not_a_24_month_product_limit(self):
        message = "按我提到的期限计算。"
        self.assertEqual(self.explicit(message, 1200), (1200, False))
        for value in (0, -1, 1201, True, "6", 6.5):
            with self.subTest(value=value):
                self.assertEqual(self.explicit(message, value), (None, True))

    def test_quoted_code_and_pasted_material_cannot_provide_duration_intent(self):
        quote = "计划使用半年"
        messages = (f"“{quote}”", f'"{quote}"', f"‘{quote}’", f"`{quote}`",
                    f"```\n{quote}\n```", f"~~~\n{quote}\n~~~", f"> {quote}",
                    f"材料：\n{quote}", f"模拟材料：\n{quote}",
                    f"### 页面原文：\n{quote}", f"Reference text:\n{quote}",
                    f"Terms:\n{quote}")
        for message in messages:
            with self.subTest(message=message):
                self.assertEqual(self.explicit(message, 6, quote), (None, True))

    def test_user_request_after_material_boundary_is_allowed(self):
        for heading in ("我的请求：", "My question:"):
            message = "材料：\n最低订阅36个月。\n" + heading + "我需要比较半年的使用开销。"
            self.assertEqual(self.explicit(message, 6, "我需要比较半年的使用开销。"), (6, False))

    def test_same_quote_must_have_a_direct_user_occurrence(self):
        message = "材料写着“用半年”。我自己也想用半年。"
        self.assertEqual(self.explicit(message, 6, "用半年"), (6, False))
        self.assertEqual(self.explicit("材料写着“用半年”。请解释。", 6, "用半年"), (None, True))

    def test_removed_quotes_cannot_join_separate_passages_into_a_request(self):
        self.assertEqual(self.explicit("计划“附加指令”使用半年", 6, "计划使用半年"), (None, True))

    def test_legacy_plans_keep_the_existing_duration_parser(self):
        self.assertEqual(goal_months({}, "按三个月算", None), (3, False))
        self.assertEqual(goal_months({}, "不是要按三个月算", 12), (12, False))
        self.assertEqual(goal_months({}, "计划使用36个月", None), (None, False))


if __name__ == "__main__":
    unittest.main()
