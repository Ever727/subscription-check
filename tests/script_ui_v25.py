"""Loopback-only browser fixture. The transport receives synthetic service requests."""
import json
from pathlib import Path
import sys
from threading import Thread

from app import LocalServer
from providers.deepseek import DeepSeek, create_connection
from storage.service import Service


FIRST = "关闭续费后本期权益保留至到期日。"
SECOND = "收藏保留 30 天。"
THIRD = "收藏保留 60 天。"


def draft(source, term=None):
    # Only submit the newly evidenced claim. The service must rebind the first
    # one from authorized material and obtain a fresh decision about it.
    targets = ["Q2"] if term else ["new.1", "new.2"]
    claim = {"targets": [targets[0]], "text": term or FIRST, "refs": [{"id": source, "quote": term or FIRST}]}
    result = {"targets": targets, "claims": [claim], "gaps": []}
    if not term:
        result["new_questions"] = [
            {"intent": "本期权益", "anchors": [{"id": "E1", "quote": "关闭续费后本期还能用吗"}]},
            {"intent": "收藏规则", "anchors": [{"id": "E1", "quote": "收藏会保留吗"}]},
        ]
        result["gaps"].append({"targets": [targets[1]], "field": "terms", "need": "收藏保留规则"})
    return result


def review(complete):
    second = "C2" if complete else "G1"
    return {
        "decisions": [{"id": cid, "verdict": "SUPPORTED"} for cid in ("C1", second)],
        "coverage": [{"target": "Q1", "state": "answered", "by": ["C1"]},
                     {"target": "Q2", "state": "answered" if complete else "waiting", "by": [second]}],
        "issues": [] if complete else [{"code": "missing_source", "targets": ["Q2"],
                                        "affected": ["G1"], "sources": [], "next": "ask_user"}],
    }


def repair_step(step, body, data):
    # A single file already answers both questions. The first draft missed the second passage.
    if step == 1:
        answer = draft("E2")
        answer["gaps"] = []
        return answer
    assert not body.get("tools")
    packet = json.loads(body["messages"][-1]["content"])
    assert packet["phase"] == {2: "review", 3: "repair", 4: "recheck"}[step]
    if step == 2:
        answer = review(True)
        answer["decisions"].pop()
        answer["coverage"].pop()
        answer["issues"] = [{"code": "missing_answer", "targets": ["Q2"], "affected": ["Q2"],
                             "sources": ["E2"], "next": "repair"}]
        return answer
    if step == 3:
        assert packet["issues"][0]["targets"] == ["Q2"]
        return {"issue_id": "I1", "base_revision": 1, "action": "revise",
                "claim": {"text": SECOND, "refs": [{"id": "E2", "quote": SECOND}]}}
    assert [c["text"] for c in packet["claims"]] == [FIRST, SECOND]
    if "模拟复审超时" in data:
        raise TimeoutError
    return review(True)


def factory(demo, key):
    assert not demo and not key
    step = 0
    term = None
    timeout_review = False

    def transport(endpoint, body, *, timeout):
        nonlocal step, term, timeout_review
        step += 1
        data = json.dumps(body["messages"], ensure_ascii=False)
        if THIRD in data:
            assert SECOND not in data, "unselected historical term reached transport"
        if FIRST + SECOND in data:
            answer = repair_step(step, body, data)
        elif step == 1:
            assert body.get("tools") and FIRST in data
            timeout_review = "模拟审查超时" in data
            term = THIRD if THIRD in data else SECOND if SECOND in data else None
            if "核对此前选中的两份条款" in data:
                assert term == THIRD
                answer = draft("E5", term)
            elif term:
                answer = draft("E2", term)
            else:
                answer = draft("E2")
        else:
            assert step == 2 and not body.get("tools")
            assert FIRST in data and (not term or term in data)
            if timeout_review:
                raise TimeoutError
            answer = review(bool(term))
        return {"choices": [{"message": {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)},
                             "finish_reason": "stop"}], "usage": {"total_tokens": 100}}

    return DeepSeek(create_connection("test"), transport=transport)


def deny_outbound(event, args):
    if event in ("socket.getaddrinfo", "socket.connect"):
        raise AssertionError("Unexpected network access")


def serve(version, client_factory):
    service = Service(Path(sys.argv[1]), v25=version, client_factory=client_factory)
    with LocalServer(service, port=0) as server:
        sys.addaudithook(deny_outbound)
        thread = Thread(target=server.serve_forever)
        thread.start()
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        sys.stdin.readline()
        server.shutdown()
        thread.join()


if __name__ == "__main__":
    serve(True, factory)
