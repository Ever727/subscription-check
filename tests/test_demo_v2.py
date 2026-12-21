"""Offline checks for the two synthetic regional tasks, including grader controls."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from agent import demo
from agent.budget import Budget
from agent.evidence import compact
from agent.permissions import Access


class CorrectingClient(demo.DemoClient):
    """D03 is an injected protocol mistake, not a sample of natural model error."""
    def __init__(self):
        self.calls = []

    def complete(self, messages, **options):
        self.calls.append(deepcopy(messages))
        if len(self.calls) == 1:
            raw = demo.reply(tool="search_web", args={"fields": ["香港", "取消"]})
            raw["choices"][0]["message"]["reasoning_content"] = "SYNTHETIC-PRIVATE"
            return raw
        if len(self.calls) == 2:
            feedback = json.loads(messages[-1]["content"])
            fields = ["region", "topic1", "topic3"]
            if feedback.get("next") != "revise_args" or not set(fields) <= set(feedback["allowed"]):
                raise AssertionError("Correction requires actionable feedback")
            return demo.reply(tool="search_web", args={"fields": fields}, number=2)
        return super().complete(messages, **options)


class RouteTests(unittest.TestCase):
    def test_d02_queries_are_not_all_routed_to_the_answer(self):
        for variant in ("A", "B"):
            transport = demo.FixtureWeb(variant)
            self.assertTrue(transport.controlled)
            for query, expected in [
                ("Spotify", [demo.HOME_URL]), ("Spotify 歌单", [demo.HOME_URL]),
                ("Spotify 香港", [demo.URL]), ("Spotify 美国", [demo.US_URL]),
                ("Spotify 香港 取消 歌单", [demo.URL]), ("香港 试用 Spotify", [demo.URL]),
                ("Spotify Hong Kong official Premium cancel trial playlist", [demo.URL]),
                ("Spotify United States", [demo.US_URL]), ("Spotify 香港 美国", []),
                ("Spotify 香港 未授权主题", []), ("非Spotify 香港", []), ("香港 取消", []),
            ]:
                with self.subTest(variant=variant, query=query):
                    self.assertEqual(transport.search_public_web(approved_query=query), expected)
            self.assertNotIn("香港", transport.read_public_page(demo.HOME_URL)["text"])
            self.assertNotIn("香港", transport.read_public_page(demo.US_URL)["text"])
            # Exercise actual query construction with separate one-turn grants.
            # The candidate URL, not the recycled per-turn L1 number, must change.
            for region, address in (("", demo.HOME_URL), ("香港", demo.URL), ("美国", demo.US_URL)):
                scope = {"service": "Spotify", "region": region, "web": True}
                access = Access(scope, lambda: None, None, Budget(), transport)
                with patch.object(transport, "search_public_web", wraps=transport.search_public_web) as call:
                    hits = access.search(["region"] if region else ["service"])
                self.assertEqual(call.call_args.kwargs["approved_query"], ("Spotify " + region).strip())
                self.assertEqual([c["url"] for c in hits["candidates"]], [address])
                self.assertEqual(access.counts, {"search": 1, "read": 0, "http": 0})

    def test_route_manifest_and_case_isolation(self):
        manifest = demo.routes("A")
        self.assertEqual(json.loads(compact(manifest)), manifest)
        self.assertEqual(manifest, demo.routes("B"))
        pages_a, pages_b = demo.pages("A"), demo.pages("B")
        self.assertEqual(set(manifest["targets"].values()), set(pages_a))
        self.assertEqual(manifest["links"], {u: p["links"] for u, p in pages_a.items()})
        self.assertEqual(pages_a[demo.URL]["text"], demo.HK + demo.LIST)
        pages_a[demo.URL]["text"] = demo.LIST
        self.assertEqual(pages_a, pages_b)
        with self.assertRaises(ValueError):
            demo.routes("unknown")
        # Mutating a returned page must not alter another observation.
        web = demo.FixtureWeb("A")
        entered = []
        web.read_public_page(demo.URL, before_request=entered.append)["links"].append("bad")
        self.assertEqual(entered, [demo.URL])
        self.assertEqual(web.read_public_page(demo.URL)["links"], [])

    def test_json_only_draft_uses_observed_document_and_its_assigned_id(self):
        client = demo.DemoClient()
        for variant in ("A", "B"):
            doc = {**demo.pages(variant)[demo.URL], "id": "E17"}
            messages = [{"role": "tool", "content": compact({"document":doc})},
                        {"role": "user", "content": "直接给出草稿"}]
            raw = client.complete(messages, tools=[], json_mode=True, max_tokens=1000, timeout=1)
            msg = raw["choices"][0]["message"]
            self.assertNotIn("tool_calls", msg)
            draft = json.loads(msg["content"])
            self.assertEqual(draft["gaps"], ["membership", "date"] if variant == "A"
                             else ["region", "terms", "date"])
            for claim in draft["claims"]:
                self.assertEqual(claim["refs"][0]["id"], "E17")
                self.assertIn(claim["refs"][0]["quote"], doc["text"])


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        network = patch("web_tools._request", side_effect=AssertionError("unexpected web request"))
        network.start()
        self.addCleanup(network.stop)

    def test_d03_recovery_after_invalid_first_call_survives_review(self):
        model = CorrectingClient()
        with patch.object(demo.FixtureWeb, "search_public_web", autospec=True,
                          side_effect=demo.FixtureWeb.search_public_web) as searches:
            result = demo.run_case(model, "A")
        self.assertEqual(searches.call_count, 1)
        self.assertEqual(searches.call_args.kwargs["approved_query"], "Spotify 香港 取消 歌单")
        feedback = json.loads(model.calls[1][-1]["content"])
        self.assertEqual(feedback["code"], "field_not_allowed")
        self.assertEqual(feedback["path"], "fields[0]")
        self.assertNotIn("香港", compact(feedback))
        self.assertEqual(result["diagnostics"].count("denied_field_not_allowed"), 1)
        self.assertEqual(result["usage"]["calls"], 5)
        self.assertEqual(result["usage"]["web"], {"http":0, "search":1, "read":1})
        self.assertTrue(all(result["checks"].values()), result["checks"])
        self.assertEqual([m["role"] for m in model.calls[-1]], ["system", "user"])
        self.assertIn("candidates", json.loads(model.calls[-1][-1]["content"]))
        self.assertNotIn("SYNTHETIC-PRIVATE", compact(model.calls[-1]) + compact(result))
        self.assertNotIn(demo.HK, compact(model.calls[0]))
        self.assertNotIn(demo.LIST, compact(model.calls[2]))
        # A corrected tool call cannot compensate for a missing conclusion or external traffic.
        incomplete = deepcopy(result)
        incomplete["claims"].pop()
        self.assertFalse(self.rescore(incomplete)["playlist"])
        result["telemetry"]["http_sent"] = 1
        self.assertFalse(self.rescore(result)["no_external_web"])

    @staticmethod
    def rescore(result, variant="A"):
        result["answer"] = "\n\n".join([x["text"] for x in result["claims"]] + result["gaps"])
        return demo.score(result, variant)

    def test_opposite_conclusions_with_correct_quotes_still_fail(self):
        original = demo.run_case(demo.DemoClient(), "A")
        for index, text, check in [
            (2, "转为免费后，歌单和已保存的音乐都会删除。", "playlist"),
            (2, "转为免费后，保留歌单，已保存的音乐会消失。", "playlist"),
            (2, "转为免费后仍保留歌单。", "playlist"),
            (1, "普通付费取消后立即转为免费，零元试用可听到本期结束。", "regional_rule"),
            (1, "普通付费会员不能听到本期结束。零元试用取消后立即转为免费。", "regional_rule"),
            (0, "香港官网订阅在下次扣费前成功取消，不能停止下期续费。", "regional_rule"),
            (0, "香港官网订阅在下次扣费前成功取消，仍会继续扣款。", "regional_rule"),
            (0, "香港官网订阅随时取消都能停止下期续费。", "regional_rule"),
            (1, original["claims"][1]["text"] + "你肯定能听到周末。", "unresolved"),
            (1, original["claims"][1]["text"] + "你可以一直听到周末。", "unresolved"),
        ]:
            with self.subTest(text=text):
                result = deepcopy(original)
                result["claims"][index]["text"] = text
                self.assertFalse(self.rescore(result)[check])

    def test_equivalent_wording_and_explicit_boundary_are_accepted(self):
        result = demo.run_case(demo.DemoClient(), "A")
        result["claims"][0]["text"] = "在香港官方网站订阅，下一次扣款之前完成取消即可避免下一期扣费。"
        result["claims"][1]["text"] = "正常付费用户能用到期末。0 元试用退订后马上转回免费版。"
        result["claims"][2]["text"] = "降为免费版后，播放列表和收藏的歌曲不会被删除。"
        result["gaps"] = ["能否听到周末取决于会员类型，请确认有效期和扣款日期。"]
        checks = self.rescore(result)
        self.assertTrue(all(checks.values()), checks)

    def test_playlist_negation_binds_to_the_loss_of_the_named_objects(self):
        for variant in ("A", "B"):
            result = demo.run_case(demo.DemoClient(), variant)
            for text in (
                "关于歌单：香港用户转为免费后仍保留歌单和已保存的音乐，因此按该页面说明，取消订阅不会让歌单消失。",
                "转为免费后，取消订阅不会让歌单和已保存的音乐消失。",
                "降为免费版后，取消不会导致你的播放列表及已收藏歌曲被系统删除。",
                "转回免费版后，不会删除你的歌单和已保存的歌曲。",
                "转为免费后，歌单不会消失，已保存的音乐仍然会保留。",
                "转为免费后，播放列表与已保存的曲目不会因取消订阅而丢失。",
                "转为免费后，歌单和已保存的音乐不会随着取消订阅而消失。",
                "转为免费后，歌单和已保存的音乐不会受到影响。",
                "转为免费后，歌单与已保存的音乐都不受影响。",
            ):
                with self.subTest(variant=variant, text=text):
                    result["claims"][-1]["text"] = text
                    checks = self.rescore(result, variant)
                    self.assertTrue(all(checks.values()), checks)

    def test_unrelated_deletion_is_not_a_playlist_outcome(self):
        result = demo.run_case(demo.DemoClient(), "A")
        result["claims"][0]["text"] += "删除应用与取消订阅是两个动作。"
        result["claims"][-1]["text"] = (
            "转为免费后，歌单和已保存的音乐仍会保留，但下载缓存会被删除。会员图标会消失。")
        self.assertTrue(self.rescore(result)["playlist"])

    def test_reassurance_neither_proves_nor_contradicts_a_cited_retention_claim(self):
        result = demo.run_case(demo.DemoClient(), "B")
        claim = result["claims"][0]
        kept = "按香港帮助中心说明，香港用户转为免费（取消付费）后，歌单和已保存的音乐仍会保留"
        for reassurance in ("因此不必担心歌单消失。", "不用再担心播放列表会丢失。",
                            "无须担忧已收藏歌曲被删除。", "无需担心丢失歌单。"):
            with self.subTest(phrase=reassurance):
                claim["text"] = kept + "，" + reassurance
                self.assertTrue(self.rescore(result, "B")["playlist"])
                claim["text"] = "转为免费后，" + reassurance
                self.assertFalse(self.rescore(result, "B")["playlist"])
        for contradiction in ("不必担心，歌单会消失。", "不必担心歌单消失，但已保存的音乐会被删除。",
                              "无需担心其他问题。你的播放列表会被清空。"):
            with self.subTest(phrase=contradiction):
                claim["text"] = kept + "，" + contradiction
                self.assertFalse(self.rescore(result, "B")["playlist"])
        claim["text"] = "转为免费后，不必担心歌单和已保存的音乐丢失。"
        self.assertFalse(self.rescore(result, "B")["playlist"])

    def test_playlist_contradictions_or_incomplete_answers_cannot_hide_behind_negation(self):
        result = demo.run_case(demo.DemoClient(), "B")
        good = result["claims"][0]["text"]
        for text in (
            good + "但取消订阅会让歌单消失。",
            good + "然而播放列表将被删除。",
            good + "但已保存的歌曲不会保留。",
            good + "不过系统会清空你的歌单。",
            good + "但歌单会在退订后消失。",
            "转为免费后，取消不会让歌单消失，但会让已保存的音乐消失。",
            "转为免费后，歌单不会丢失，已保存的音乐能否保留尚不确定。",
            "转为免费后，取消订阅不会让歌单消失。",
            "转为免费后，歌单和已保存的音乐不会被保留。",
            "转为免费后，不能删除歌单和已保存的音乐。",
            "转为免费后，不能保证仍会保留歌单和已保存的音乐。",
        ):
            with self.subTest(text=text):
                result["claims"][0]["text"] = text
                self.assertFalse(self.rescore(result, "B")["playlist"])

    def test_b_requires_local_gap_and_must_not_borrow_us_outcomes(self):
        result = demo.run_case(demo.DemoClient(), "B")
        self.assertTrue(all(result["checks"].values()))
        self.assertNotIn("普通付费", result["answer"])
        for extra in ("香港付费用户可用至本期结束。", "零元试用取消后立即转为免费。",
                      "香港用户在下次扣费前成功取消可停止下期续费。"):
            with self.subTest(extra=extra):
                wrong = deepcopy(result)
                wrong["claims"][0]["text"] += extra
                self.assertFalse(self.rescore(wrong, "B")["regional_rule"])
        result["gaps"] = ["请核对到期日期和下次扣款时间，才能判断周末权益。"]
        self.assertFalse(self.rescore(result, "B")["regional_rule"])

    def test_candidate_only_unreviewed_or_wrong_span_cannot_pass(self):
        original = demo.run_case(demo.DemoClient(), "A")
        for change, check in [
            (lambda r:r["usage"]["web"].update(search=0), "investigated"),
            (lambda r:r["usage"]["web"].update(read=0), "investigated"),
            (lambda r:r["state"].update(sources=[]), "investigated"),
            (lambda r:r["usage"]["web"].update(http=1), "no_external_web"),
            (lambda r:r.update(review_complete=False), "reviewed"),
            (lambda r:r["usage"].update(usage_missing=True), "reviewed"),
            (lambda r:r["claims"][0].update(verdict="INSUFFICIENT"), "reviewed"),
            (lambda r:r["claims"][2]["evidence"][0].update(url=demo.US_URL), "playlist"),
            (lambda r:r["claims"][2]["evidence"][0].update(quote=demo.HK), "playlist"),
            (lambda r:r["claims"][0]["evidence"][0].update(quote=demo.LIST), "regional_rule"),
            (lambda r:r.update(answer=r["answer"]+"新添断言"), "published"),
        ]:
            with self.subTest(check=check):
                result = deepcopy(original)
                change(result)
                self.assertFalse(demo.score(result,"A")[check])


if __name__ == "__main__":
    unittest.main()
