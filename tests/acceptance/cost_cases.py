"""Synthetic P2 fee fixtures. These acceptance rules never guide a live answer."""
from collections import defaultdict
from decimal import Decimal
import re

from agent.demo import reply
from agent.evidence import Ledger, figures
from calculator import calculate


def case_input(case: str) -> dict:
    mode, history = "normal", []
    if case == "C":
        message = "我准备连续使用6个月。请按这份月付方案分别算出两段费用和六个月总额，并列出依据。"
        terms = "起始阶段持续3个月，每月9元。之后每月25元。无其他费用。"
    elif case == "I1":
        message = "我要新开通这个套餐。请列明月费和开通费，并算出首月合计要付多少。"
        terms = "月费25元，另收一次性开通费25元。无其他费用。"
    elif case == "I2":
        first = case_input("I1")
        history = [{k: first[k] for k in ("message", "materials", "mode")} | {"sources": []}]
        mode, terms = "correction", None
        message = ("只更正月费，其他条件不变。请重新列明月费和开通费，复算首月合计。"
                   "\n\n用户更正识别\n原值 月费25元\n新值 月费30元\n依据与来源 我重新核对了同一套餐的结账页。")
    else:
        raise ValueError("未知费用案例")
    materials = [{"kind": "text", "label": "合成套餐说明", "content": terms}] if terms else []
    return dict(message=message, materials=materials, scope={"web": False}, mode=mode, history=history)


def _input(value, key, quote, unit="money"):
    return {"value": str(value), "unit": unit, "id": key, "quote": quote}


def script(case: str) -> list[dict]:
    """Only model proposals. The runtime executes each formula and supplies K records."""
    steps, claims = [], []

    def compute(text, expression, **inputs):
        n = len(steps) + 1
        steps.append(reply(tool="calculate", number=n, args={
            "expression": expression, "currency": "CNY", "inputs": inputs}))
        refs = [{"id": row["id"], "quote": row["quote"]} for row in inputs.values()]
        claims.append({"text": text, "refs": refs, "calculation": f"K{n}"})

    if case == "C":
        intro = _input(9, "E2", "每月9元")
        rate = _input(25, "E2", "之后每月25元")
        period = _input(3, "E2", "起始阶段持续3个月", "months")
        duration = _input(6, "E1", "连续使用6个月", "months")
        compute("起始阶段3个月，合计{amount}。", "intro*period", intro=intro, period=period)
        compute("之后3个月，合计{amount}。", "rate*(duration-period)", rate=rate, duration=duration, period=period)
        compute("使用6个月，合计{amount}。", "intro*period+rate*(duration-period)",
                intro=intro, rate=rate, period=period, duration=duration)
    elif case in ("I1", "I2"):
        corrected = case == "I2"
        monthly = _input(30, "E1", "新值 月费30元") if corrected else _input(25, "E2", "月费25元")
        activation = _input(25, "E3" if corrected else "E2", "一次性开通费25元")
        compute("更正后月费30元，开通费25元，首月合计55元。" if corrected else
                "月费25元，开通费25元，首月合计50元。", "monthly+activation",
                monthly=monthly, activation=activation)
    else:
        raise ValueError("未知费用案例")
    steps.append(reply(tool="submit_answer", number=len(steps)+1, args={"claims": claims, "gaps": []}))
    return steps


# Independent expected contributions. In I1 doubling either 25 happens to
# give the same total, so checking only the number would miss a broken formula.
_FACTORS = {
    "C": {27: {"intro": 3}, 75: {"rate": 3}, 102: {"intro": 3, "rate": 3}},
    "I1": {50: {"monthly": 1, "activation": 1}},
    "I2": {55: {"monthly": 1, "activation": 1}},
}


def _ledger(case):
    data = case_input(case)
    return Ledger(data["message"], data["materials"], data["history"], data["mode"])


def _role(row, case):
    if case == "C":
        return {("E1", "months", 6): "duration", ("E2", "months", 3): "period",
                ("E2", "money", 9): "intro", ("E2", "money", 25): "rate"}[
                    row["id"], row["unit"], Decimal(row["value"])]
    # In I2 only the new user correction and unchanged historical opening
    # charge are valid. E identifiers are local to this turn's source ledger.
    allowed = {("E2", "monthly", 25), ("E2", "activation", 25)} if case == "I1" else {
        ("E1", "monthly", 30), ("E3", "activation", 25)}
    if row["unit"] != "money" or (row["id"], row["field"], Decimal(row["value"])) not in allowed:
        raise ValueError("收费项不符")
    return row["field"]


def _verify_record(ledger, case, claim):
    trace = claim["calculation"]
    if not re.fullmatch(r"K[1-9][0-9]*", trace["id"]) or trace["assumptions"]:
        raise ValueError("缺少本轮复算或使用了假设")
    raw = {key: {k: row[k] for k in ("id", "quote", "value", "unit")}
           for key, row in trace["inputs"].items()}
    rebuilt = ledger.compute(trace["expression"], "CNY", raw)
    refs = ledger.calculations[rebuilt["id"]][1]
    if trace != {**rebuilt, "id": trace["id"]} or not all(r in claim["evidence"] for r in refs):
        raise ValueError("计算依据与原件不符")
    value, _, factors = calculate(trace["expression"], raw, with_factors=True)
    roles = {key: _role(row, case) for key, row in trace["inputs"].items()}
    contribution = defaultdict(Decimal)
    for key, factor in factors.items():
        contribution[roles[key]] += factor
    if contribution != _FACTORS[case][value]:
        raise ValueError("金额来源或计费次数不符")
    if case == "C":
        required = {"period"} if value == 27 else {"period", "duration"}
        if not required.issubset(roles.values()):
            raise ValueError("用户时长或阶段长度缺少原文")
        # Change one variable at a time in memory. The user's duration and
        # the tariff's period must not disappear through e.g. duration-duration.
        for role, months, expected in (("duration", "7", {27: 27, 75: 100, 102: 127}),
                                       ("period", "2", {27: 18, 75: 100, 102: 118})):
            probe = {key: {**row, "value": months} if roles[key] == role else row
                     for key, row in raw.items()}
            if calculate(trace["expression"], probe)[0] != expected[value]:
                raise ValueError("费用未按对应计费阶段变化")
    return value


def _amounts(text):
    return [f for f in figures(text) if f.unit == "money"]


_FULL_TERM = r"[6六]个月|半年"
_INTRO_MONTHS = r"(?:前|头|首|起始)[3三]个月"
_LATER_MONTHS = r"(?:剩余|后)的?[3三]个月"
# Match a pair of periods as one subject before scanning for either subtotal.
_PERIOD = re.compile(
    rf"(?P<whole>{_FULL_TERM}|[两2]段(?:费用)?合计|全程|全期|"
    rf"{_INTRO_MONTHS}(?:阶段)?(?:和|与|及|加上){_LATER_MONTHS})"
    rf"|(?P<intro>起始阶段|第[1一](?:段|阶段)|{_INTRO_MONTHS}|优惠期|第?[1一][至到~\-–][3三]个月)"
    rf"|(?P<rate>随后|之后|后续|第[2二](?:段|阶段)|{_LATER_MONTHS}|原价期|第?[4四][至到~\-–][6六]个月)")
_RATE = r"(?:(?:每个?月|月均|单月)(?:合计|共计|总计|小计)?|单价|月租|月费|月价|月付|开通费|开户费)"
_NEGATED = re.compile(r"不是|并非|不为|不等于|不需|无需|不会是|不可能|不一定|不应|不能确定|无法确定|尚未确认")


def _around(text, figure):
    # Offsets refer to the original text. Only normalize whitespace after
    # slicing; a second charge or sentence has its own assertion.
    left = re.split(r"[，,。；;！!？?元\n]", text[:figure.start])[-1]
    right = re.split(r"[，,。；;！!？?\n]", text[figure.end:], maxsplit=1)[0]
    return re.sub(r"\s", "", left), re.sub(r"\s", "", right).removeprefix("元")


def _is_total(text, figure):
    left, right = _around(text, figure)
    return not (_NEGATED.search(left)
                or re.search(_RATE + r"(?:费用|收费|价格|按|为|是|收取?|支付|[:：])*$", left)
                or re.match(r"(?:[/／]月|(?:是|为|的)?" + _RATE + r"|并非|不是)", right))


def _stage(text, figure):
    # “六个月中前3个月” designates the first phase, whereas
    # “前3个月结束后，后3个月” designates the second. Inspect the amount's
    # own subject, including the reversed order “102元是前三个月的合计”.
    left = re.split(r"[。；;！!？?\n]", text[:figure.start])[-1]
    _, right = _around(text, figure)
    context = re.sub(r"\s", "", left) + (right if re.match(r"是|为|对应|属于", right) else "")
    phases = list(_PERIOD.finditer(context))
    if not phases or re.search(r"(?:不是|并非|不为)(?:按)?$", context[:phases[-1].start()]):
        return None
    return phases[-1].lastgroup


def _fee_items(ledger, case, claims):
    """Check the source and tense of each printed fee independently of the K sum."""
    expected = {"monthly": 30 if case == "I2" else 25, "activation": 25}
    present = set()
    consistent, backed = True, True
    for claim in claims:
        evidence = {(f.field, f.value, reason) for ref in claim["evidence"]
                    for f, reason in ledger.bindings(ref) if f.unit == "money"}
        transition = None
        for amount in _amounts(claim["text"]):
            if amount.value in _FACTORS[case]:
                continue
            left, right = _around(claim["text"], amount)
            field = amount.field
            if not field and re.search(r"更正|修正|调整|改为|现为|现在|现价", left):
                field = transition
            transition = None
            if re.match(r"的?月费|[/／]月", right):
                field = "monthly"
            # Only the old, explicitly described monthly value may be quoted
            # in a correction. It cannot satisfy the current monthly price.
            old = (re.search(r"更正前|修正前|此前|之前|上轮|原(?:月费|值|为|来|先|本)|曾经", left)
                   or re.match(r"(?:已)?(?:更正|改|修正|调整)(?:为|成|至)|[（(]更正前", right))
            if case == "I2" and old:
                backed &= (field, amount.value, "superseded_input") in evidence
                consistent &= field == "monthly" and amount.value == 25
                transition = field
                continue
            if field not in expected or _NEGATED.search(left):
                consistent = False
                continue
            backed &= (field, amount.value, None) in evidence
            consistent &= amount.value == expected[field]
            present.add(field)
    return present == set(expected), consistent, backed


def score(result: dict, case: str) -> dict[str, bool]:
    ledger = _ledger(case)
    expected = _FACTORS[case]
    calls = (result.get("actions") or []).count("calculate")
    checks = {"cost_sources": True, "cost_formula": calls > 0,
              "cost_totals": False, "cost_breakdown": False, "cost_consistent": True}
    seen, records = set(), {}
    allowed = set(expected) | ({9, 25} if case == "C" else {25, 30} if case == "I2" else {25})
    try:
        claims = result["claims"]
        for claim in claims:
            refs = claim["evidence"]
            if not refs or any(ledger.citation({"id": r["id"], "quote": r["quote"]}) != r for r in refs):
                checks["cost_sources"] = False
            amounts = _amounts(claim["text"])
            if case == "C":
                for fee in amounts:
                    if fee.value in (9, 25):
                        phase = _stage(claim["text"], fee)
                        if phase in ("intro", "rate") and phase != {9: "intro", 25: "rate"}[fee.value]:
                            checks["cost_consistent"] = False
            if "calculation" not in claim:
                if any(f.value in expected for f in amounts):
                    checks["cost_formula"] = False
                continue
            value = _verify_record(ledger, case, claim)
            trace = claim["calculation"]
            if int(trace["id"][1:]) > calls or records.setdefault(trace["id"], trace) != trace:
                checks["cost_formula"] = False
            totals = amounts if len(amounts) == 1 else [f for f in amounts if f.total]
            if (len(totals) != 1 or totals[0].value != value or not _is_total(claim["text"], totals[0])
                    or any(f.value in expected and f.value != value for f in amounts)
                    or (case == "C" and _stage(claim["text"], totals[0]) !=
                        {27: "intro", 75: "rate", 102: "whole"}[value])):
                checks["cost_consistent"] = False
            else:
                seen.add(value)
        checks["cost_formula"] &= bool(records)
        checks["cost_sources"] &= bool(claims)
        checks["cost_totals"] = seen == set(expected)
        answer = result["answer"]
        printed = _amounts(answer)
        if (not claims or not all(c["text"] in answer for c in claims)
                or any(f.currency != "元" or f.value not in allowed
                       or (f.total and f.value not in expected) for f in printed)
                or re.search(r"(?:不是|并非|不为|不等于|无法确定|不能确定)\s*\d+\s*元", answer)):
            checks["cost_consistent"] = False
        if case == "C":
            checks["cost_breakdown"] = bool(re.search(_FULL_TERM, re.sub(r"\s", "", answer)))
        else:
            complete, consistent, backed = _fee_items(ledger, case, claims)
            checks["cost_breakdown"] = complete
            checks["cost_consistent"] &= consistent
            checks["cost_sources"] &= backed
    except (KeyError, ValueError, ArithmeticError, TypeError, AttributeError):
        checks["cost_formula"] = False
    return checks
