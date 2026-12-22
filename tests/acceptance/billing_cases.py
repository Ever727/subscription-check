"""Synthetic plan fixtures and independent fee checks. No expectations enter a live prompt."""
from decimal import Decimal, InvalidOperation
import re

from agent.demo import reply
from agent.evidence import Ledger, figures
from calculator import calculate
from . import cost_cases


def case_input(case):
    source = {"C6": "C", "C2": "C", "F1": "I1", "F2": "I2"}[case]
    data = cost_cases.case_input(source)
    if case == "C2":
        data["message"] = "我准备连续使用2个月。请按这份月付方案算出这两个月的总额，并列出依据。"
    return data


def _ref(key, quote, value=None, unit="money"):
    ref = {"id": key, "quote": quote}
    if value is not None:
        ref.update(value=str(value), unit=unit)
    return ref


def proposal(case):
    """For offline rehearsals only. Specify the rates, never the intended totals."""
    if case in ("C6", "C2"):
        n = 6 if case == "C6" else 2
        goal = "period_cost"
        refs = {
            "use": _ref("E1", f"连续使用{n}个月", n, "months"),
            "intro": _ref("E2", "起始阶段持续3个月", 3, "months"),
            "low": _ref("E2", "每月9元", 9),
            "rate": _ref("E2", "之后每月25元", 25),
            "scope": _ref("E2", "无其他费用。"),
        }
        charges = [{"kind": "recurring", "basis": "month",
                    "stages": [{"price": "low", "duration_ref": "intro"}, {"price": "rate"}]}]
    elif case in ("F1", "F2"):
        corrected = case == "F2"
        material = "E3" if corrected else "E2"
        goal = "first_period"
        refs = {
            "use": _ref("E1", "首月"),
            "open": _ref("E2" if corrected else "E1", "我要新开通这个套餐"),
            "monthly": _ref("E1", "新值 月费30元", 30) if corrected else _ref("E2", "月费25元", 25),
            "activation": _ref(material, "一次性开通费25元", 25),
            "scope": _ref(material, "无其他费用。"),
        }
        charges = [{"kind": "recurring", "basis": "month",
                    "stages": [{"price": "monthly"}]},
                   {"kind": "once", "price": "activation", "event": "open"}]
    else:
        raise ValueError("未知计费验收案例")
    return {"goal": goal, "currency": "CNY", "horizon": "use", "refs": refs,
            "charges": charges, "coverage_refs": ["scope"]}


def script(case):
    return [reply(tool="calculate_plan", args=proposal(case)),
            reply(tool="submit_answer", number=2, args={"plan_id": "P1", "claims": [], "gaps": []})]


def _expected(case):
    # Enumerate each billed month, independent of the production interval calculation.
    # Keep the source field in the key: a duplicated 25 and a missing 25 do not cancel.
    if case in ("C6", "C2"):
        periods = {}
        for month in range(1, (6 if case == "C6" else 2) + 1):
            key = ("E2", "monthly", 9 if month <= 3 else 25)
            periods.setdefault(key, []).append(month)
        return periods
    return {("E1", "monthly", 30) if case == "F2" else ("E2", "monthly", 25): [1],
            ("E3" if case == "F2" else "E2", "activation", 25): []}


def _valid_source(ledger, price, refs):
    cite = ledger.citation({"id": price["id"], "quote": price["quote"]})
    return (price["unit"] == "money" and cite in refs
            and price["version"] == cite["version"] and price["turn"] == cite["turn"]
            and any(not blocked and f.unit == "money" and f.value == Decimal(price["value"])
                    and f.start == price["offset"] and f.field == price["field"]
                    for f, blocked in ledger.bindings(cite)))


def _matches_expression(trace, factors):
    # The month-by-month oracle supplies the expected contributions. Verify that
    # even equal-price fees really contribute separately in the published trace.
    value, used, actual = calculate(trace["expression"], trace["inputs"], with_factors=True)
    return value == Decimal(trace["value"]) and actual == factors and used == set(trace["inputs"])


def _displayed(claim, case, period, amounts):
    trace = claim["calculation"]
    line = trace["billing"]
    text = claim["text"]
    observed = [(n.value, n.currency) for n in figures(text) if n.unit == "money"]
    single = line.get("cycles") == 1
    if single:
        amounts = amounts[-1:]
    return (line["period"] == period and bool(line["label"] and line["derivation"])
            and ("一次性" if period == "开通时" else period) in text
            and all(line[k] in text for k in ("label", "condition"))
            and (single or all(line[k] in text for k in ("quantity", "unit_price")))
            and ("更正" in line["condition"]) == (case == "F2" and period != "开通时")
            and ("为" if single else "合计") + trace["value"] + "元" in text
            and observed == [(value, "元") for value in amounts])


def score(result, case):
    source = case_input(case)
    ledger = Ledger(source["message"], source["materials"], source["history"], source["mode"])
    expected = _expected(case)
    total = {"C6": 102, "C2": 18, "F1": 50, "F2": 55}[case]
    checks = dict(cost_plan=False, cost_sources=False, cost_cycles=False, cost_totals=False,
                  cost_dependencies=False, cost_display=False)
    try:
        claims = result["claims"]
        rows = [c for c in claims if "calculation" in c]
        if len(rows) != len(expected) + 1:
            return checks
        traces = [c["calculation"] for c in rows]
        records = [t["billing"] for t in traces]
        plans = {b["plan_id"] for b in records}
        checks["cost_plan"] = ("calculate_plan" in result["actions"] and "calculate" not in result["actions"]
                               and len(plans) == 1 and bool(re.fullmatch(r"P[1-9]\d*", next(iter(plans))))
                               and all(t["turn"] == ledger.turn and t["ledger_version"] == ledger.version
                                       and t["currency"] == "CNY" and t["display_unit"] == "元"
                                       and not t["assumptions"] for t in traces)
                               and all(b["role"] == "line" for b in records[:-1])
                               and records[-1]["role"] == "total")
        ids = [b["line_id"] for b in records]
        total_inputs = traces[-1]["inputs"]
        checks["cost_dependencies"] = (len(set(ids)) == len(ids)
                                       and all(b["line_id"] == t["id"] == f'{b["plan_id"]}.K{i}'
                                               for i, (b, t) in enumerate(zip(records, traces), 1))
                                       and all(not b["depends_on"] for b in records[:-1])
                                       and sorted(records[-1]["depends_on"]) == sorted(ids[:-1])
                                       and sorted((v["id"], v["value"], v["turn"]) for v in total_inputs.values())
                                       == sorted((t["id"], t["value"], t["turn"]) for t in traces[:-1])
                                       and _matches_expression(traces[-1], dict.fromkeys(total_inputs, 1)))
        cited = all(c["evidence"] and all(ledger.citation({"id": r["id"], "quote": r["quote"]}) == r
                                          for r in c["evidence"]) for c in claims)
        total_refs = rows[-1]["evidence"]
        cited &= all(r in total_refs for c in rows[:-1] for r in c["evidence"])
        cited &= any("无其他费用" in r["quote"] for r in total_refs)
        correct = cycles = display = True
        prices = {}
        used = set()
        for claim, trace, line in zip(rows[:-1], traces[:-1], records[:-1]):
            ref = line["price_ref"]
            cited &= ref == trace["inputs"]["price"] and _valid_source(ledger, ref, claim["evidence"])
            key = (ref["id"], ref["field"], Decimal(ref["value"]))
            if key in used or key not in expected:
                return checks
            used.add(key)
            months = expected[key]
            times = len(months) or 1
            interval = (months[0], months[-1]) if months else (None, None)
            cycles &= (line["start"], line["end"]) == interval
            cycles &= line["cycles"] == times and line["units"] == 1
            cycles &= line["factors"] == {line["price_key"]: times}
            prices[line["price_key"]] = times
            correct &= Decimal(trace["value"]) == key[2] * times
            correct &= _matches_expression(trace, {"price": times})
            period = "开通时"
            if months:
                period = f"第{months[0]}至第{months[-1]}个月" if times > 1 else "第1个月"
                count = trace["inputs"]["cycles"]
                cycles &= count["unit"] == "months" and count["id"] == line["plan_id"]
                cycles &= Decimal(count["value"]) == times and count["turn"] == ledger.turn
            display &= line["quantity"] == (f"{times}个月" if months else "1次")
            display &= line["unit_price"] == ref["value"] + ("元/月" if months else "元/次")
            display &= _displayed(claim, case, period, (key[2], key[2] * times))
            if case in ("C6", "C2"):
                units = {(r["id"], f.value) for r in claim["evidence"]
                         for f, reason in ledger.bindings(r) if not reason and f.unit == "months"}
                cited &= {("E1", 6 if case == "C6" else 2), ("E2", 3)} <= units
        checks["cost_sources"] = cited and used == set(expected)
        checks["cost_cycles"] = cycles and len(prices) == len(expected) and prices == records[-1]["factors"]
        checks["cost_totals"] = correct and sum(Decimal(t["value"]) for t in traces[:-1]) == total == Decimal(
            traces[-1]["value"])
        visible = result["answer"]
        total_period = {"C6": "连续使用6个月", "C2": "连续使用2个月"}.get(case, "首月")
        checks["cost_display"] = (display and not result["gaps"] and all(c["text"] in visible for c in rows)
                                  and _displayed(rows[-1], case, total_period, (total,))
                                  and sum(n.unit == "money" for n in figures(visible))
                                  == 1 + sum(1 if len(months) <= 1 else 2 for months in expected.values()))
    except (KeyError, IndexError, TypeError, ValueError, InvalidOperation):
        # Unknown structure must not turn into a partial pass.
        checks["cost_plan"] = False
    return checks
