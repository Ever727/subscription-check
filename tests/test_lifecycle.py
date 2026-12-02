"""Subscription-stage regressions with fixed model responses and local storage."""

import json
import tempfile
import unittest
from pathlib import Path

from chat_agent import analyze_chat
from conversations import ConversationStore
from exit_task import summary_for_model
from model_profiles import Profile
from sessions import Sessions
from test_agent import COMPLETE_TERMS, OFFER, PNG, TERMS, client_with, finding, turn, upload


def analyze(message, response, *, previous=None, **data):
    return analyze_chat(
        {"message": message, "consent": True, **data},
        lambda: client_with(response),
        previous=previous,
    )


def observation(answer, field):
    return next(item for item in answer["task"]["items"] if item["field"] == field)


class LifecycleTest(unittest.TestCase):
    def test_before_subscribing_prioritizes_cost_without_requesting_account_pages(self):
        result = analyze(
            "我还没开通，想看费用。\n" + OFFER + TERMS + "\n按三个月算",
            turn(*COMPLETE_TERMS, stage="before", focus="cost", months=3, duration_quote="按三个月算"),
        )
        self.assertEqual(result.answer["presentation"]["stage"], "before")
        self.assertEqual(result.answer["presentation"]["lead"], "cost")
        self.assertEqual(result.answer["estimate"]["amount"], "51.00 元")
        self.assertNotIn("renewal_state", result.answer["task"]["visible_fields"])
        self.assertNotIn("obligation", result.answer["task"]["visible_fields"])
        self.assertFalse(any("操作后" in question for question in result.answer["questions"]))

    def test_before_subscribing_can_ask_cancellation_terms_without_becoming_exit_task(self):
        first = analyze(OFFER + TERMS, turn(*COMPLETE_TERMS, stage="before"))
        follow_up = analyze(
            "开通后要提前多久取消？",
            turn(stage="unknown", focus="cancel"),
            previous=first.context,
        )
        self.assertEqual(follow_up.context["stage"], "before")
        self.assertEqual(follow_up.answer["presentation"]["lead"], "terms")
        self.assertEqual(follow_up.context["task_id"], first.context["task_id"])
        cutoff = next(item for item in follow_up.answer["facts"] if item["field"] == "cutoff")
        self.assertEqual(cutoff["status"], "found")
        self.assertNotIn("renewal_state", follow_up.answer["task"]["visible_fields"])

    def test_active_subscription_shows_the_quoted_next_billing_date(self):
        text = "我已经开通了。自动续费已开启。下次扣费时间为2027年1月2日。"
        result = analyze(text, turn(stage="active", focus="renewal", observations=[
            finding("renewal_state", "active", "自动续费已开启"),
            finding("next_billing_at", "2027年1月2日", "下次扣费时间为2027年1月2日"),
        ]))
        self.assertEqual(result.answer["presentation"]["lead"], "task")
        self.assertIn("next_billing_at", result.answer["task"]["visible_fields"])
        date = observation(result.answer, "next_billing_at")
        self.assertEqual(date["status"], "found")
        self.assertEqual(date["values"][0]["text"], "2027年1月2日")
        self.assertFalse(any("操作后" in question for question in result.answer["questions"]))

    def test_next_billing_date_requires_billing_evidence_and_an_asserted_statement(self):
        for text in (
            "会员有效期至2027年1月2日。",
            "如果下次扣费时间为2027年1月2日。",
            "无法确认下次扣费时间为2027年1月2日。",
        ):
            with self.subTest(text=text):
                result = analyze(text, turn(stage="active", observations=[
                    finding("next_billing_at", "2027年1月2日", text.rstrip("。")),
                ]))
                self.assertEqual(observation(result.answer, "next_billing_at")["status"], "unknown")
        result = analyze("下次扣费时间为2027年1月2日", turn(stage="active", observations=[
            finding("next_billing_at", "2027年2月2日", "下次扣费时间为2027年1月2日"),
        ]))
        self.assertEqual(observation(result.answer, "next_billing_at")["status"], "unknown")

    def test_stage_changes_keep_subscription_evidence_and_isolate_new_tasks(self):
        before = analyze(OFFER + TERMS, turn(*COMPLETE_TERMS, stage="before"))
        active = analyze("已经开通，自动续费已开启。下次扣费时间为2027年1月2日。", turn(stage="active", observations=[
            finding("renewal_state", "active", "自动续费已开启"),
            finding("next_billing_at", "2027年1月2日", "下次扣费时间为2027年1月2日"),
        ]), previous=before.context)
        after = analyze("自动续费已关闭", turn(stage="unknown", observations=[
            finding("renewal_state", "closed", "自动续费已关闭"),
        ]), previous=active.context, update_kind="result")
        self.assertEqual(after.context["stage"], "exit")
        self.assertEqual(before.context["task_id"], after.context["task_id"])
        self.assertEqual(before.context["findings"], after.context["findings"])
        self.assertEqual(observation(after.answer, "renewal_state")["status"], "review")
        self.assertEqual(len(observation(after.answer, "renewal_state")["values"]), 1)
        self.assertEqual(observation(after.answer, "next_billing_at")["status"], "unknown")
        self.assertNotIn("2027年1月2日", str(summary_for_model(after.context)))

        another = analyze("我想看另一项订阅", turn(stage="unknown", same_subscription=False), previous=after.context)
        self.assertEqual(another.context["stage"], "unknown")
        self.assertNotEqual(another.context["task_id"], after.context["task_id"])
        self.assertEqual(another.context["findings"], [])
        self.assertEqual(another.context["observations"], [])

    def test_missing_stage_in_older_model_responses_defaults_to_neutral_terms(self):
        result = analyze(OFFER + TERMS, turn(*COMPLETE_TERMS))
        self.assertEqual(result.context["stage"], "unknown")
        self.assertEqual(result.answer["presentation"]["lead"], "terms")
        self.assertEqual(result.answer["task"]["visible_fields"], [])
        self.assertFalse(any("操作后" in question for question in result.answer["questions"]))

    def test_review_and_restart_preserve_active_stage_and_next_billing_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ConversationStore(Path(directory) / "history.sqlite3")
            store.initialize()
            sessions = Sessions(store)
            identifier = "d" * 32
            profile = Profile("test", "模拟模型", "https://example.invalid/v1", "fake", auth="none")
            payload = {
                "conversation_id": identifier, "after_turn": 0, "revision": 0,
                "message": "我已经订阅，核对下一次扣费时间。",
                "attachments": [upload("续费页面.png", PNG)],
            }
            preview = sessions.preview(payload, profile)
            draft = sessions.consume({"preview_id": preview["preview_id"], "consent": True}, profile)
            analyzed = analyze_chat(
                {**draft["payload"], "consent": True},
                lambda: client_with(turn(stage="active", focus="renewal", observations=[
                    finding("next_billing_at", "2027年1月2日", "下次扣费时间为2027年1月2日", "F1"),
                ])),
                previous=draft["previous"], prepared_content=draft["content"],
            )
            sent = sessions.append(draft, analyzed, profile.label)
            evidence = sent["answer"]["reviews"][0]["evidence_id"]
            confirmed = sessions.review({
                "conversation_id": identifier, "revision": sent["revision"], "turn": 1,
                "decisions": [{"evidence_id": evidence, "action": "confirm"}],
            })
            self.assertEqual(confirmed["answer"]["presentation"]["stage"], "active")
            self.assertEqual(observation(confirmed["answer"], "next_billing_at")["status"], "found")

            restarted = Sessions(ConversationStore(store.path))
            saved = restarted.read(identifier)
            self.assertEqual(saved["turns"][0]["answer"], json.loads(json.dumps(confirmed["answer"])))
            follow_up = restarted.preview({
                "conversation_id": identifier, "after_turn": 1, "revision": saved["revision"],
                "message": "继续核对续费。",
            }, profile)
            self.assertEqual(follow_up["summary"]["订阅阶段"], "active")
            self.assertIn("2027年1月2日", str(follow_up["summary"]))
