"""In-memory regression for a second investigation after independent review."""
import json
import unittest
from unittest.mock import Mock

from agent.budget import Budget
from agent.demo import reply
from . import evidence_cases, scenarios
from .trace import Playback, Recorder, normalize_data


class ReviewPlaybackTest(unittest.TestCase):
    def test_retry_with_two_parallel_skill_calls_preserves_main_history(self):
        initial = evidence_cases.script("G")[0]["choices"][0]["message"]["tool_calls"][0]
        draft = json.loads(initial["function"]["arguments"])
        retry = reply({"verdicts": [{"id": "C1", "verdict": "SUPPORTED"}],
                       "missing": ["截止时间冲突"], "retry": True})
        skills = reply(tool="consult_skill", args={"name": "material_analysis"}, number=2)
        other = reply(tool="consult_skill", args={"name": "subscription_exit"}, number=3)
        skills["choices"][0]["message"]["tool_calls"].extend(other["choices"][0]["message"]["tool_calls"])
        passed = reply({"verdicts": [{"id": key, "verdict": "SUPPORTED"} for key in ("C1", "C2", "G1")],
                        "missing": [], "retry": False})
        client = Mock()
        client.complete.side_effect = [
            reply(tool="list_evidence", args={}), reply({"claims": draft["claims"][1:], "gaps": []}),
            retry, skills, reply(draft), passed,
        ]
        recorded = Recorder("G", "original")
        result = scenarios.run_case("G", client=client, recorder=recorded)
        recorded.finish(result)
        self.assertTrue(all(result["checks"].values()), result["checks"])
        self.assertEqual([step["stage"] for step in result["usage"]["stages"]],
                         ["agent", "agent", "review", "agent", "draft", "review"])
        self.assertEqual(result["actions"].count("consult_skill"), 2)

        playback = Playback(recorded.rows)
        replayed = Recorder("G", "replay")
        budget = Budget(clock=lambda: playback.now, estimate=playback.estimate)
        replayed.finish(scenarios.run_case("G", client=playback, recorder=replayed, budget=budget))
        self.assertEqual(normalize_data(recorded.rows), normalize_data(replayed.rows))
