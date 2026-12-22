"""Serve only the public R2 scripts to the loopback browser tests."""
import json

from agent.demo import reply
from agent.state import R2
from agent.tools import WEB
from providers.deepseek import DeepSeek, create_connection
from tests.acceptance import fixtures_r2
from tests.script_ui_v25 import serve


CASES = {row["message"]: (case, index) for case, rows in fixtures_r2.cases().items()
         for index, row in enumerate(rows, 1)}
REPAIR = "关闭续费后收藏会怎样？"
RETAINED = "仍可查看。"
CORRECT = "试用用户的收藏保留 30 天。"
WRONG = "试用用户的收藏保留 60 天。"


def repair(step, packet):
    """Reject one of two sentences about the same question. Never echo the rejected draft."""
    assert packet.get("phase") == {1: None, 2: "review", 3: "repair", 4: "recheck"}[step]
    if step == 1:
        return reply(tool="submit_answer", args={"answers": [{
            "question": {"intent": "收藏规则", "anchors": [{"id": "E1", "quote": REPAIR}]},
            "claims": [{"text": RETAINED, "refs": [{"id": "E2", "quote": RETAINED}]},
                       {"text": WRONG, "refs": [{"id": "E2", "quote": CORRECT}]}]
        }]})
    if step == 2:
        assert [row["text"] for row in packet["claims"]] == [RETAINED, WRONG]
        return reply({"goals": [{"id": "Q1", "status": "partial"}],
                      "decisions": [{"id": "C1", "verdict": "SUPPORTED"},
                                    {"id": "C2", "verdict": "INSUFFICIENT"}],
                      "issues": [{"code": "wrong_period", "affected": ["C2"],
                                  "sources": ["R2"], "next": "repair"}]})
    if step == 3:
        issue, = packet["issues"]
        assert issue["affected"] == ["C2"]
        return reply({"issue_id": issue["issue_id"], "base_revision": 1, "action": "revise",
                      "claim": {"text": CORRECT, "refs": [{"id": "R2"}]}})
    assert [row["text"] for row in packet["claims"]] == [RETAINED, CORRECT]
    if "模拟复审超时" in packet["request"]:
        raise TimeoutError
    return reply({"goals": [{"id": "Q1", "status": "complete"}], "issues": [],
                  "decisions": [{"id": key, "verdict": "SUPPORTED"} for key in ("C1", "C2")]})


def factory(demo, key):
    assert not demo and not key
    step = 0

    def transport(endpoint, body, *, timeout):
        nonlocal step
        step += 1
        packet = json.loads(body["messages"][1]["content"])
        assert not WEB.intersection(tool["function"]["name"] for tool in body.get("tools", []))
        if packet.get("phase"):
            assert not body.get("tools")
        if packet["request"].startswith(REPAIR):
            return repair(step, packet)
        case, turn = CASES[packet["request"]]
        if packet.get("phase") == "review":
            return fixtures_r2.review(case, turn, packet)
        return fixtures_r2.draft(case, turn, step)

    return DeepSeek(create_connection("fixture"), transport=transport)


if __name__ == "__main__":
    serve(R2, factory)
