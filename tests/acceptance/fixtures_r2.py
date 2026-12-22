"""Public regression inputs, scripted actions, and independent structural assertions."""
from decimal import Decimal

from agent.demo import reply
from agent.state import R3


def cases():
    # Only this projection enters a preview. Keep assertions and review scripts local.
    def turn(message, material, selection=()):
        return {"message": message, "material": material, "history_selection": list(selection)}

    return {
        "exit": [
            turn("关闭续费后，本期权益还能用吗？收藏会怎样？",
                 "甲套餐关闭续费后，本期权益保留至到期。"),
            turn("这是同一套餐的收藏条款，请补充回答。", "关闭续费后，同一套餐的收藏保留 30 天。", [1])],
        "cost": [
            turn("连续使用八个月共多少钱？请解释费用构成。",
                 "甲套餐前 3 个月每月 16 元，之后按标准月费续费。本套餐仅收月费。"),
            turn("这是同一套餐的续费页，请接着算。", "甲套餐标准月费每月 27 元，续费仅收月费。", [1])],
    }


def _question(quote):
    return {"intent": quote, "anchors": [{"id": "E1", "quote": quote}]}


def draft(case, turn, step):
    if case == "exit":
        if turn == 1:
            answers = [
                {"question": _question("本期权益还能用吗"),
                 "claims": [{"text": "关闭续费后，本期权益仍可使用至到期。",
                             "refs": [{"id": "E2", "quote": "本期权益保留至到期"}]}]},
                {"question": _question("收藏会怎样"),
                 "gaps": [{"field": "terms", "text": "请补充关闭续费后收藏如何处理的条款。"}]}]
        else:
            answers = [{"question": {"id": "Q2"}, "claims": [
                {"text": "关闭续费后，同一套餐的收藏仍可保留 30 天。",
                 "refs": [{"id": "E2", "quote": "同一套餐的收藏保留 30 天"}]}]}]
    elif step == 1:
        old = "E2" if turn == 1 else "E4"
        stages = [{"price": {"id": old, "quote": "每月 16 元"},
                   "duration_ref": {"id": old, "quote": "前 3 个月"},
                   "scope_refs": [{"id": old, "quote": "本套餐仅收月费"}]}]
        if turn == 2:
            stages.append({"price": {"id": "E2", "quote": "每月 27 元"},
                           "condition_refs": [{"id": old, "quote": "之后按标准月费续费"}],
                           "scope_refs": [{"id": "E2", "quote": "续费仅收月费"}]})
        return reply(tool="calculate_plan", args={
            "question": _question("连续使用八个月共多少钱？请解释费用构成。") if turn == 1 else {"id": "Q1"},
            "goal": "period_cost", "currency": "CNY",
            "horizon": {"id": "E1", "quote": "连续使用八个月"} if turn == 1 else {"id": "F1"},
            "charges": [{"kind": "recurring", "basis": "month", "stages": stages}]})
    else:
        claims = [{"text": "前三个月按每月 16 元计，共 48 元。", "uses": ["P1.K1"]}]
        if turn == 2:
            claims.extend([{"text": "后五个月每月 27 元，共 135 元。", "uses": ["P1.K2"]},
                           {"text": "连续使用八个月共需 183 元。", "uses": ["P1.K3"]}])
        answers = [{"question": {"id": "Q1"}, "plan_id": "P1", "claims": claims}]
        if turn == 1:
            answers[0]["gaps"] = [{"field": "price", "text": "请补充第 4 至第 8 个月适用的标准月费。"}]
    return reply(tool="submit_answer", args={"answers": answers}, number=step)


def review(case, turn, packet):
    # Stub for the service integration test, not an assessment of semantic understanding.
    candidates = packet["claims"] + packet["gaps"]
    if packet.get("contract_version") == R3:
        result = {"batch": packet["batch"], "review": [
            {"id": row["id"], "status": "supported"} for row in candidates]}
    else:
        states = {("exit", 1): ["complete", "waiting"], ("exit", 2): ["complete", "complete"],
                  ("cost", 1): ["partial"], ("cost", 2): ["complete"]}
        result = {"goals": [{"id": f"Q{i}", "status": value}
                            for i, value in enumerate(states[case, turn], 1)],
                  "decisions": [{"id": row["id"], "verdict": "SUPPORTED"} for row in candidates],
                  "issues": []}
    if case == "cost":
        if turn == 1:
            result["confirmed_changes"] = [1]
        # Use independent fixture labels. Mirroring the proposed rows would
        # approve an implementation that pooled both stages' scope citations.
        refs = {row["quote"]: alias for alias, row in packet["refs"].items()}
        items = [{"line": "C1", "ref": refs["每月 16 元"], "scope_refs": [refs["本套餐仅收月费"]]}]
        if turn == 2:
            items.append({"line": "C2", "ref": refs["每月 27 元"], "scope_refs": [refs["续费仅收月费"]]})
        result["fee_checks"] = [{"plan_id": "P1", "items": items, "excluded": [], "unresolved": []}]
    return reply(result)


def _stable_sources(turns, claims):
    for row in claims:
        if not row.get("evidence") and not row.get("depends_on"):
            return False
        for cite in row.get("evidence", []):
            n = cite["turn_id"]
            if not 1 <= n <= len(turns):
                return False
            source = turns[n-1]
            by_id = {item["source_id"]: item["content"] for item in source["materials"]}
            by_id[source["user_source_id"]] = source["message"]
            if (cite["source_id"] not in by_id or cite["version"] != 1 or not cite["quote"]
                    or not by_id[cite["source_id"]].startswith(cite["quote"], cite["offset"])):
                return False
    return True


def _billing(claims, turn):
    rows = [c["calculation"] for c in claims if c.get("calculation")]
    expected = [(1, 3, 16, 48, 1)]
    if turn == 2:
        expected.append((4, 8, 27, 135, 2))
    lines = [r for r in rows if r["billing"]["role"] == "line"]
    totals = [r for r in rows if r not in lines]
    actual = [(b["start"], b["end"], Decimal(b["price_ref"]["value"]),
               Decimal(row["value"]), b["price_ref"]["turn"])
              for row in lines for b in [row["billing"]]]
    role, amount = ("subtotal", 48) if turn == 1 else ("total", 183)
    return {
        "prices_and_ranges": sorted(actual) == expected and all(row["currency"] == "CNY" for row in rows),
        "summary": len(totals) == 1 and totals[0]["billing"]["role"] == role
                   and Decimal(totals[0]["value"]) == amount,
        "dependencies": len(totals) == 1 and set(totals[0]["billing"]["depends_on"]) == {r["id"] for r in lines},
        "explanation": any(not c.get("calculation") and c.get("depends_on") for c in claims),
        "selected_duration": any(ref["turn_id"] == 1 and "八" in ref["quote"]
                                 for c in claims for ref in c.get("evidence", [])),
    }


def score(case, turn, session, result):
    """Grade visible outcomes and references. Meaning still needs an independent human check."""
    claims, gaps, questions = (result[k] for k in ("claims", "gaps", "questions"))
    turns = session["turns"]
    current = {q["question_id"] for q in questions}
    original = {q["question_id"] for q in turns[0]["result"]["questions"]}
    visible = {c["id"] for c in claims + result.get("gap_items", [])}
    linked = {k for q in questions for k in q["by"]}
    text = result["answer"]
    checks = {
        "same_task": len(turns) == turn and turns[0]["task_id"] == turns[-1]["task_id"]
                     and result["state"]["task_delta"]["revision"] == turn,
        "same_questions": bool(current) and len(current) == len(questions) and current == original,
        "visible": bool(visible) and linked == visible and all(c["text"] in text for c in claims)
                   and all(g in text for g in gaps),
        "sources": bool(claims) and _stable_sources(turns, claims),
        "reviewed": result["review_complete"] is True and result["execution"] == "complete"
                    and all(c["verdict"] in ("SUPPORTED", "CONDITIONAL") for c in claims),
        "gap_resolved": ((len(gaps) == 1 and result["status"] == "partial") if turn == 1
                         else not gaps and result["status"] == "complete"),
    }
    if case == "exit":
        checks.update(
            entitlement=any(r["turn_id"] == 1 and "权益" in r["quote"]
                            for c in claims for r in c["evidence"]),
            collection=(any("收藏" in g for g in gaps) if turn == 1 else
                        any("收藏" in c["text"] and ("30" in c["text"] or "三十" in c["text"])
                            and any(r["turn_id"] == 2 and "30" in r["quote"] for r in c["evidence"])
                            for c in claims)),
            goals=len(questions) == 2 and sorted(q["state"] for q in questions)
                  == ["answered", "waiting" if turn == 1 else "answered"])
    else:
        checks.update(_billing(claims, turn))
    return checks
