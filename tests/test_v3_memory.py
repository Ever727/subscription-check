"""Only synthetic in-memory V3 sessions. No model or filesystem access."""
from copy import deepcopy
import json
import unittest

from agent.v3 import memory


def terms(text="前3个月每月16元，仅收月费。"):
    return {"kind": "text", "label": "套餐条款", "content": text}


def fact(text, sources, **extra):
    return {"statement": text, "sources": sources, **extra}


def dump(view):
    return json.dumps(view, ensure_ascii=False)


class MemoryTest(unittest.TestCase):
    def setUp(self):
        self.s = memory.init(dict(id="test", turns=[]))
        self.first = self.s["active_task"]

    @property
    def task(self):
        return self.s["tasks"][self.s["active_task"]]

    def preview(self, message="继续", docs=(), selected=(), scope=None, **kw):
        data = {"message": message, "history_selection": list(selected), "demo": False,
                "recipient": "fixture", "mode": "normal", **kw}
        files = deepcopy(list(docs))
        scope = scope or {"service": "甲", "region": "香港"}
        draft = memory.view(self.s, data, files, scope)
        return {**draft, "scope": scope, "materials": files, "message": message, "model": "mock",
                "recipient": data["recipient"], "demo": data["demo"]}

    def submit(self, draft, memo=None, **overrides):
        result = dict(answer="讨论结果", review={"decision": "approve"},
                      read_sources=[d["id"] for d in draft["documents"]], memory=memo)
        result.update(overrides)
        memory.commit(self.s, draft, result)
        return self.s["turns"][-1]

    def edit(self, **data):
        memory.change(self.s, {"task_id": self.task["id"], **data})

    def setup_cost(self):
        self.submit(self.preview("计划连续使用八个月。", [terms()]), {
            "facts": [fact("八个月", ["U1"]), fact("前三个月16元", ["E1"])],
            "open_questions": ["后续月费？"]})
        self.submit(self.preview("补交续费页", [terms("标准月费27元")], [1]), {
            "facts": [fact("标准价27元", ["E2"])], "open_questions": [],
            "summary": {"text": "标准价27元，价格已补齐", "sources": ["E2"]}},
            answer="已计算183元")

    def test_only_selected_sources_are_visible_not_old_model_answers(self):
        self.setup_cost()
        self.assertEqual(self.task["open_questions"], [])
        empty = dump(self.preview())
        for label in ["八个月", "16元", "27元", "183元", "续费页"]:
            self.assertNotIn(label, empty)
        second = self.preview(selected=[2])
        self.assertIn("标准月费27元", dump(second))
        self.assertNotIn("八个月", dump(second))
        self.assertNotIn("标准价27元", dump(second))
        both = self.preview(selected=[1, 2])
        self.assertEqual(len(both["memory"]["facts"]), 3)
        self.assertNotIn("183元", dump(both))
        self.assertNotIn("task_id", both["memory"])
        self.assertNotIn("dependencies", dump(both["memory"]))

    def test_correction_is_local_reversible_and_does_not_mutate_history(self):
        self.setup_cost()
        before = deepcopy(self.s["turns"])
        self.edit(action="correct", source_id="E2", old="27元", new="29元", basis="重看原件")
        view = self.preview(selected=[1, 2])
        self.assertNotIn("27元", dump(view))
        self.assertIn("29元", dump(view))
        self.assertEqual(view["correction_selection"], ["C1"])
        self.assertEqual(view["memory"]["summary"], "")
        for hidden in [self.preview(selected=[1]), self.preview(selected=[1, 2], correction_selection=[])]:
            for token in ["27元", "29元", "重看原件", "183元"]:
                self.assertNotIn(token, dump(hidden))
        with self.assertRaises(ValueError):
            self.preview(selected=[1], correction_selection=["C1"])
        self.assertEqual(before, self.s["turns"])
        self.submit(view, {"facts": [fact("用户纠正后29元", ["C1"])]})
        self.edit(action="revoke", event_id="C1")
        new = self.preview(selected=[1, 2, 3])
        self.assertIn("标准月费27元", dump(new))
        self.assertNotIn("29元", dump(new))
        self.assertNotIn("标准价27元", dump(new))  # re-read, do not revive old claims
        with self.assertRaises(ValueError):
            self.edit(action="revoke", event_id="C1")

    def test_correction_disambiguates_codepoint_offsets_and_overlap(self):
        self.submit(self.preview("原文", [terms("🎵12元 + 12元")]))
        op = dict(action="correct", source_id="E1", old="12元", new="15元", basis="复核")
        for fields in [{}, {"offset": True}, {"offset": 2}, {"offset": 1, "version": 2}, {"region": "左"}]:
            with self.assertRaises(ValueError):
                self.edit(**op, **fields)
        self.edit(**op, offset=1)
        with self.assertRaises(ValueError):
            self.edit(**op, offset=1)
        self.assertIn("🎵███ + 12元", dump(self.preview(selected=[1])))
        self.edit(**op, offset=7)
        self.assertIn("🎵███ + ███", dump(self.preview(selected=[1])))

    def test_image_correction_hides_entire_original_and_counts_as_user_confirmation(self):
        pic = dict(kind="image", label="page", content="private-image-fixture", page=3)
        self.submit(self.preview("请核对", [pic]))
        op = dict(action="correct", source_id="E1", old="开", new="已关", basis="用户核对")
        with self.assertRaises(ValueError):
            self.edit(**op)
        self.edit(**op, region="右上开关")
        page = self.preview(selected=[1])
        self.assertNotIn(pic["content"], dump(page))
        correction = next(d for d in page["documents"] if d["kind"] == "correction")
        self.assertEqual(correction["region"], "右上开关")
        self.assertEqual(correction["content"], "已关")
        self.assertNotIn("已关", dump(self.preview(selected=[1], correction_selection=[])))

    def test_observation_order_needs_additional_confirmation(self):
        self.submit(self.preview("起始", [terms("原页面")]))
        for args in [{"same_subscription": 1}, {"later_observation": True},
                     {"same_subscription": True, "later_observation": "yes"}]:
            with self.assertRaises(ValueError):
                self.preview(selected=[1], mode="after", **args)
        with self.assertRaises(ValueError):
            self.preview(mode="after", same_subscription=True)
        after = self.preview(selected=[1], mode="after", same_subscription=True)
        self.assertIn("先后未知", dump(after))
        self.assertFalse(after["later_observation"])
        later = self.preview(selected=[1], mode="after", same_subscription=True, later_observation=True)
        self.assertTrue(later["documents"][0]["later_observation"])

    def test_task_switch_and_reopen_after_50_turns(self):
        self.setup_cost()
        memory.select_task(self.s, {"title": "另一项订阅"})
        other = self.s["active_task"]
        for n in range(47):
            self.submit(self.preview(f"另一项材料{n}"))
        with self.assertRaises(ValueError):
            self.preview(selected=[1, 2])
        with self.assertRaises(ValueError):
            self.edit(action="correct", source_id="E2", old="27", new="29", basis="错误任务")
        memory.select_task(self.s, {"task_id": self.first})
        with self.assertRaises(ValueError):
            self.preview(selected=[49])
        self.assertNotIn("27元", dump(self.preview()))
        current = self.preview(selected=[1, 2])
        self.assertEqual(current["number"], 50)
        self.assertIn("标准月费27元", dump(current))
        self.assertNotIn("另一项", dump(current))
        self.assertNotIn(other, dump(current))

    def test_long_same_task_caps_notes_and_keeps_originals_available(self):
        for index in range(49):
            self.submit(self.preview(f"第{index+1}轮材料"), {
                "facts": [fact("记" * 450, [f"U{index+1}"],
                               status="disputed" if index == 0 else "active")]})
        draft = self.preview(selected=range(1, 50))
        self.assertEqual(len(draft["documents"]), 50)
        self.assertIn("第1轮材料", dump(draft))
        facts = draft["memory"]["facts"]
        self.assertEqual(facts[0]["id"], "F1")
        self.assertEqual(facts[-1]["id"], "F49")
        self.assertLess(len(facts), 49)
        self.assertIn("部分事实", dump(draft["notices"]))

    def test_stale_selection_and_provider_changes_never_merge(self):
        self.setup_cost()
        for selected in [[0], [1, 1], [True], [3]]:
            with self.assertRaises(ValueError):
                self.preview(selected=selected)
        for args in [{"mode": "switch"}, {"scope": {"region": "美国"}}, {"demo": True},
                     {"recipient": "other"}]:
            with self.assertRaises(ValueError):
                self.preview(selected=[1], **args)
            new = self.preview(**args)
            self.assertEqual(new["mode"], "switch")
            self.assertNotIn("27元", dump(new))
            self.assertEqual(self.s["active_task"], self.first)
        stale = self.preview()
        self.edit(action="withdraw", fact_id="F1")
        with self.assertRaises(ValueError):
            self.submit(stale)
        with self.assertRaises(ValueError):
            self.edit(action="withdraw", fact_id="F2", task_revision=0)
        self.assertNotIn("F1", dump(self.preview(selected=[1])["memory"]))
        self.submit(self.preview(mode="switch"))
        self.assertNotEqual(self.s["active_task"], self.first)

    def test_invalid_optional_memory_does_not_poison_other_records(self):
        self.setup_cost()
        for invalid in [
            {"facts": [fact("假", ["Z20"])]}, {"facts": [fact("假", ["U3"], replaces="F1")]},
            {"facts": [{"invalid": 1}]}, {"facts": "bad"}, {"summary": "bad"},
            {"summary": {"text": "混入无权资料", "sources": ["E1"]}}, {"open_questions": [None]},
        ]:
            turn = self.submit(self.preview(), invalid)
            self.assertEqual(turn["result"]["answer"], "讨论结果")
            self.assertEqual(turn["result"]["memory_status"], "skipped")
            self.assertEqual(self.task["summary"], "")
            self.assertEqual(len(self.task["facts"]), 3)
        self.submit(self.preview(), {"facts": [fact("被拒", ["U10"])]}, review={"decision": "revise"})
        self.assertNotIn("被拒", dump(self.task))

    def test_terms_cannot_be_replaced_or_declared_conflicting_by_replaces(self):
        self.setup_cost()
        self.submit(self.preview("有另一份", [terms("29元")], [1, 2]), {
            "facts": [fact("新标准价29元", ["E3"], replaces="F3")]})
        self.assertEqual([f["status"] for f in self.task["facts"][-2:]], ["active", "uncertain"])
        self.assertNotIn("replaced_by", self.task["facts"][-2])
        old = self.preview(selected=[1, 2])
        self.assertNotIn("29元", dump(old))
        self.assertNotIn("E3", dump(old["memory"]))
        self.assertIn("待核", dump(old["memory"]["notices"]))

    def setup_dispute(self):
        self.submit(self.preview("报价", [terms("月费37元")]), {
            "facts": [fact("月费37元", ["E1"])]})
        self.submit(self.preview("同一套餐", [terms("月费39元")], [1]), {
            "facts": [fact("两页月费不一致", ["E2", "E1"], status="disputed",
                           conflicts_with=["F1"])]})

    def test_dispute_returns_on_undo_without_reviving_ordinary_claims(self):
        self.setup_dispute()
        before = [self.preview(selected=x)["memory"] for x in ([1], [2], [1, 2])]
        self.edit(action="correct", source_id="E1", old="37元", new="39元", basis="重看")
        self.assertNotIn("37元", dump(self.preview(selected=[1, 2])))
        self.submit(self.preview(selected=[1, 2], correction_selection=[]), {
            "facts": [fact("原件内容被遮挡", ["E1"])]})
        self.edit(action="revoke", event_id="C1")
        for i, selected in enumerate(([1], [2], [1, 2])):
            memo = self.preview(selected=selected)["memory"]
            self.assertEqual(memo, before[i])
            if len(selected) == 1:
                self.assertIn("争议", dump(memo["notices"]))
                self.assertNotIn("两页月费不一致", dump(memo))
        self.assertNotIn("原件内容被遮挡", dump(self.preview(selected=[1, 2, 3])))
        self.assertNotIn("争议", dump(self.preview(selected=[3])))

    def test_dispute_waits_for_every_revoke_and_respects_explicit_withdrawal(self):
        self.setup_dispute()
        self.edit(action="withdraw", fact_id="F1")
        self.edit(action="correct", source_id="E1", old="37元", new="38元", basis="甲")
        self.edit(action="correct", source_id="E2", old="39元", new="38元", basis="乙")
        self.s = json.loads(dump(self.s))  # The suspension is part of the persisted task.
        first, second = self.s["events"][-2:]
        self.edit(action="revoke", event_id=first["id"])
        self.assertNotIn("两页月费不一致", dump(self.preview(selected=[1, 2])))
        self.edit(action="revoke", event_id=second["id"])
        memo = self.preview(selected=[1, 2])["memory"]
        self.assertEqual([(f["id"], f["status"]) for f in memo["facts"]], [("F2", "disputed")])
        self.assertNotIn("suspended_by", dump(memo))
        self.edit(action="withdraw", fact_id="F2")
        self.assertNotIn("争议", dump(self.preview(selected=[1])))
        self.submit(self.preview(selected=[1]), {"facts": [fact("月费37元", ["E1"])]})
        self.assertEqual(self.task["facts"][-1]["status"], "active")

    def test_disputed_fact_cannot_be_reinstated_by_repeating_one_source(self):
        self.setup_dispute()
        self.submit(self.preview(selected=[1]), {"facts": [
            fact("月费37元", ["E1"]), fact("月费37元", ["E1"], status="uncertain")]})
        self.assertEqual(len(self.task["facts"]), 2)
        # A pre-fix saved task can already have the duplicate. Its more
        # permissive copy must not appear even with only one page selected.
        self.task["facts"].append({**self.task["facts"][0], "id": "F3", "status": "active"})
        view = self.preview(selected=[1, 3])["memory"]
        self.assertEqual([f["status"] for f in view["facts"]], ["disputed"])
        self.assertIn("争议", dump(view["notices"]))

    def test_same_claim_in_one_receipt_cannot_be_both_active_and_disputed(self):
        for order in [("active", "disputed"), ("disputed", "active")]:
            with self.subTest(order=order):
                self.setUp()
                self.submit(self.preview("同一份材料", [terms()]), {"facts": [
                    fact("前三个月16元", ["E1"], status=s) for s in order]})
                self.assertEqual([f["status"] for f in self.task["facts"]], ["disputed"])

    def test_replaces_does_not_force_a_disputed_suggestion_through(self):
        self.submit(self.preview("使用六个月"), {"facts": [fact("用六个月", ["U1"])]})
        self.submit(self.preview("也许改为四个月", selected=[1]), {"facts": [
            fact("用四个月", ["U2"], status="disputed"),
            fact("用四个月", ["U2"], replaces="F1")]})
        self.assertEqual([f["status"] for f in self.task["facts"]], ["active", "disputed"])
        self.assertNotIn("replaced_by", self.task["facts"][0])

    def test_web_source_can_be_reopened_without_sending_its_hidden_history(self):
        item = dict(id="W1_1", turn=1, label="帮助页", kind="web", content="网页价格27元",
                    url="https://example.org/help", original_url="https://example.org/27元")
        self.submit(self.preview(), sources=[item])
        self.assertIn("网页价格27元", dump(self.preview(selected=[1])))
        self.edit(action="correct", source_id="W1_1", old="27元", new="29元", basis="核对")
        self.assertNotIn("27元", dump(self.preview(selected=[1])))
        self.assertNotIn("example.org", dump(self.preview()))

    def test_choice_replacement_does_not_reveal_unselected_new_value(self):
        self.setup_cost()
        self.submit(self.preview("明确改为使用四个月", selected=[1, 2]), {
            "facts": [fact("改为四个月", ["U3"], kind="choice", replaces="F1")]})
        self.assertEqual(self.task["facts"][0]["status"], "superseded")
        old = self.preview(selected=[1, 2])
        self.assertNotIn("四个月", dump(old))
        self.assertNotIn("F1", dump(old["memory"]["facts"]))
        self.assertIn("已变更", dump(old["memory"]["notices"]))
        full = self.preview(selected=[1, 2, 3])
        self.assertEqual(full["memory"]["facts"][-1]["statement"], "改为四个月")

    def setup_choice_change(self):
        self.submit(self.preview("打算用六个月"), {"facts": [fact("六个月", ["U1"])]})
        change = fact("四个月或七个月，尚未决定", ["U2"], kind="user", replaces="F1")
        self.submit(self.preview("放弃六个月，四个月和七个月未定", selected=[1]),
                    {"facts": [change]})
        return change

    def test_exact_replay_of_visible_replacement_keeps_other_updates(self):
        change = self.setup_choice_change()
        prior = deepcopy(self.task["facts"])
        turn = self.submit(self.preview("只比较优惠期后", selected=[1, 2]), {
            "facts": [change, fact("只比较优惠期后", ["U3"])],
            "summary": {"text": "优惠期后按两种期间比较", "sources": ["U2", "U3"]},
            "open_questions": ["最后选择哪个期间？"]})
        self.assertEqual(turn["result"]["memory_status"], "updated")
        self.assertEqual(self.task["facts"][:-1], prior)
        self.assertEqual(self.task["facts"][-1]["id"], "F3")
        self.assertEqual(self.task["summary"], "优惠期后按两种期间比较")
        self.assertEqual(self.task["open_questions"], ["最后选择哪个期间？"])

    def test_repeat_in_same_receipt_is_idempotent_but_a_new_target_is_not_allowed(self):
        self.submit(self.preview("六个月"), {"facts": [fact("六个月", ["U1"])]})
        change = fact("四个月", ["U2"], replaces="F1")
        draft = self.preview("改为四个月", selected=[1])
        turn = self.submit(draft, {"facts": [change, change]})
        self.assertEqual(turn["result"]["memory_status"], "updated")
        self.assertEqual([f["status"] for f in self.task["facts"]], ["superseded", "active"])
        draft = self.preview("改为三个月", selected=[1, 2])
        turn = self.submit(draft, {"facts": [fact("三个月", ["U3"], replaces="F2"),
                                             fact("五个月", ["U3"], replaces="F3")]})
        self.assertEqual(turn["result"]["memory_status"], "skipped")
        self.assertEqual([f["status"] for f in self.task["facts"]], ["superseded", "active"])

    def test_stale_or_unavailable_replacements_are_still_rejected_atomically(self):
        change = self.setup_choice_change()
        prior = deepcopy(self.task["facts"])
        for extra, selected in [({}, [2]), ({"statement": "七个月"}, [1, 2]),
                                ({"sources": ["U1"]}, [1, 2]), ({"status": "uncertain"}, [1, 2]),
                                ({"kind": "choice"}, [1, 2]), ({"replaces": "F999"}, [1, 2])]:
            with self.subTest(extra=extra, selected=selected):
                turn = self.submit(self.preview(selected=selected), {"facts": [
                    fact("不得部分写入", ["U2"]), {**change, **extra}]})
                self.assertEqual(turn["result"]["memory_status"], "skipped")
                self.assertEqual(self.task["facts"], prior)
        self.edit(action="withdraw", fact_id="F2")
        turn = self.submit(self.preview(selected=[1, 2]), {"facts": [change]})
        self.assertEqual(turn["result"]["memory_status"], "skipped")

    def test_unread_source_cannot_be_recorded_by_reviewer(self):
        self.submit(self.preview("核对", [terms("一份未读文档")]), {
            "facts": [fact("第一个建议", ["U1"]), fact("伪造", ["E1"])]},
                    read_sources=["U1"])
        self.assertEqual(self.task["facts"], [])  # atomic optional update
        self.assertEqual(self.s["turns"][0]["result"]["memory_status"], "skipped")
        self.submit(self.preview("核对"), {"facts": [fact("\ud800", ["U2"])]})
        self.assertEqual(self.task["facts"], [])

    def test_conflicting_observation_requires_user_order_to_supersede(self):
        pic = {"kind": "image", "label": "页面", "content": "mock"}
        for later in (True, False):
            with self.subTest(later=later):
                self.setUp()
                self.submit(self.preview("旧页", [pic]), {"facts": [fact("显示开启", ["E1"])]})
                self.submit(self.preview("新页", [pic], [1], mode="after", same_subscription=True,
                                         later_observation=later),
                            {"facts": [fact("显示关闭", ["E2"], replaces="F1")]})
                states = [f["status"] for f in self.task["facts"]]
                self.assertEqual(states, ["superseded", "active"] if later else ["active", "uncertain"])

    def setup_two_charges(self):
        self.submit(self.preview("核对", [terms("开通费18元，月费18元")]), {
            "facts": [fact("开通费18元", ["E1"]), fact("月费18元", ["E1"])]})

    def test_dispute_only_changes_the_explicit_fact_on_a_shared_page(self):
        for refs in ([], ["F2"]):
            with self.subTest(conflicts_with=refs):
                self.setUp()
                self.setup_two_charges()
                conflict = fact("月费为18或21元", ["E1", "E2"], status="disputed")
                if refs:
                    conflict["conflicts_with"] = refs
                self.submit(self.preview("另一版", [terms("月费21元")], [1]), {"facts": [conflict]})
                self.assertEqual([f["status"] for f in self.task["facts"]],
                                 ["active", "disputed" if refs else "active", "disputed"])
                if not refs:
                    self.assertIn("争议", dump(self.preview(selected=[1, 2])["memory"]["notices"]))
                for selected, hidden in [([1], ["E2", "21元"]), ([2], ["E1", "18元", "F2"])]:
                    memo = self.preview(selected=selected)["memory"]
                    self.assertIn("争议", dump(memo["notices"]))
                    for marker in hidden:
                        self.assertNotIn(marker, dump(memo))
                self.assertNotIn("争议", dump(self.preview()["memory"]))

    def test_misplaced_dispute_label_preserves_bounded_warning_until_withdrawn(self):
        self.setup_two_charges()
        self.submit(self.preview("另一版", [terms("月费21元")], [1]), {"facts": [
            fact("月费为18或21元", ["E1", "E2"], kind="disputed", status="uncertain")]})
        self.assertEqual([f["status"] for f in self.task["facts"]], ["active", "active", "uncertain"])
        for selected, hidden in [([1], ["E2", "21元", "F3"]), ([2], ["E1", "18元", "F2"])]:
            memo = self.preview(selected=selected)["memory"]
            self.assertIn("待核", dump(memo["notices"]))
            for marker in hidden:
                self.assertNotIn(marker, dump(memo))
        both = self.preview(selected=[1, 2])["memory"]
        self.assertTrue(both["facts"][-1]["relation_pending"])
        self.assertIn("待核", dump(both["notices"]))
        self.assertNotIn("待核", dump(self.preview()["memory"]))
        self.edit(action="correct", source_id="E2", old="21元", new="18元", basis="抄录有误")
        self.assertNotIn("待核", dump(self.preview(selected=[1])["memory"]))
        self.edit(action="revoke", event_id="C1")
        self.assertIn("待核", dump(self.preview(selected=[1])["memory"]))
        self.edit(action="withdraw", fact_id="F3")
        self.assertNotIn("待核", dump(self.preview(selected=[1])["memory"]))

    def test_new_observation_cannot_replace_user_statement_about_rights(self):
        self.submit(self.preview("本期权益保留"), {"facts": [
            fact("用户称本期权益保留", ["U1"], status="uncertain")]})
        pic = dict(kind="image", label="回执", content="mock")
        self.submit(self.preview("已处理", [pic], [1], mode="after", same_subscription=True,
                                 later_observation=True),
                    {"facts": [fact("页面显示已关闭", ["E1"], replaces="F1")]})
        old, new = self.task["facts"]
        self.assertEqual([old["status"], new["status"]], ["uncertain", "uncertain"])
        self.assertNotIn("replaced_by", old)
        self.assertNotIn("replaces", new)
        self.assertTrue(new["relation_pending"])
        self.assertIn("待核", dump(self.preview(selected=[1])["memory"]["notices"]))
        self.assertNotIn("F1", dump(self.preview(selected=[2])["memory"]))

    def test_repeated_pending_relation_is_not_activated_without_a_resolution(self):
        self.setup_two_charges()
        item = fact("月费为18或21元", ["E1", "E2"])
        self.submit(self.preview("另一版", [terms("月费21元")], [1]), {
            "facts": [{**item, "kind": "disputed"}]})
        self.submit(self.preview(selected=[1, 2]), {"facts": [item]})
        self.assertEqual([f["status"] for f in self.task["facts"]], ["active", "active", "uncertain"])
        self.submit(self.preview(selected=[1, 2, 3]), {"facts": [
            fact("报价有冲突", ["E1", "E2"], status="disputed", conflicts_with=["F3"])]})
        self.edit(action="correct", source_id="E2", old="21元", new="18元", basis="抄录有误")
        self.edit(action="revoke", event_id="C1")
        self.assertEqual(self.task["facts"][2]["status"], "disputed")
        self.assertNotIn("relation_pending", self.task["facts"][2])

    def test_conflict_links_must_be_authorized_prior_fact_ids(self):
        self.setup_two_charges()
        for ids, selected, extra in [
            (["F999"], [1], {}), (["F2"], [], {}), ("F2", [1], {}),
            (["F2", "F2"], [1], {}), (["F2"], [1], {"replaces": "F1"}),
        ]:
            with self.subTest(conflicts_with=ids, selected=selected):
                draft = self.preview("新报价", [terms("月费21元")], selected)
                refs = [draft["materials"][0]["id"]] + (["E1"] if selected else [])
                result = self.submit(draft, {"facts": [
                    fact("报价不同", refs, status="disputed", conflicts_with=ids, **extra)]})
                self.assertEqual(result["result"]["memory_status"], "skipped")
                self.assertEqual([f["status"] for f in self.task["facts"]], ["active", "active"])

    def test_conflict_cannot_target_a_different_original_or_expose_unread_data(self):
        self.setup_two_charges()
        turn = self.submit(self.preview("新版", [terms("月费21元")], [1]), {"facts": [
            fact("报价不同", ["E2"], status="disputed", conflicts_with=["F2"])]})
        self.assertEqual(turn["result"]["memory_status"], "skipped")
        self.assertEqual([f["status"] for f in self.task["facts"]], ["active", "active"])

    def test_new_memo_cannot_relay_unselected_correction_through_other_fact(self):
        self.setup_cost()
        self.edit(action="correct", source_id="E2", old="27元", new="29元", basis="再次确认")
        self.submit(self.preview("继续核对", selected=[1, 2]), {
            "facts": [fact("可能泄露29元", ["U3"])],
            "open_questions": ["29元还需要确认吗？"],
            "summary": {"text": "旧话题再次确认29元", "sources": ["U3"]}})
        no_edit = self.preview(selected=[1, 2, 3], correction_selection=[])
        self.assertNotIn("29元", dump(no_edit))
        self.assertNotIn("27元", dump(no_edit))
        self.assertNotIn("再次确认", dump(no_edit))
