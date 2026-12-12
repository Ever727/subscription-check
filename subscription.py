"""Extract explicit Chinese subscription terms and compare them with planned use."""

import re
from decimal import Decimal
from evidence_scope import display_evidence, cost_scope_questions


MAX_TEXT = 8000
AMOUNT = r"(?:0|[1-9][0-9]{0,6})(?:\.[0-9]{1,2})?"
PRICE = rf"(?:(?:¥|￥|人民币)\s*(?P<prefix>{AMOUNT})(?![\d.])\s*元?|(?P<suffix>{AMOUNT})\s*元)(?!\s*(?:元|起|至|到|~|～|－|-|—|[,，]\s*\d))"
FIRST_PRICE = r"首(?:月|期)\s*(?:(?:优惠价|价格)\s*)?(?:仅需|仅|为|[:：])?\s*"
RENEWAL_PRICE = r"(?:次月起|第二个月起|第\s*2\s*个月起|续费(?:价格|价)?)\s*(?:为|按|[:：])?\s*"
MINIMUM = r"最低\s*(?:订阅|使用|合约|承诺)?\s*(?:期限|时长|期)"
HOURS = r"(?P<number>[1-9][0-9]{0,2})\s*小时"


def price_in_cents(match):
    return int(Decimal(match["prefix"] or match["suffix"]) * 100)


def number(match):
    return int(match["number"])


def money(cents):
    return f"{cents // 100}.{cents % 100:02d} 元"


def display_minimum(months):
    return f"至少 {months} 个月" if months else "无最低订阅期限"


def display_cutoff(hours):
    return "下次扣费前" if hours == 0 else f"下次扣费前至少 {hours} 小时"


FIELDS = {
    "first_price": ("首期价格", "请补充开通页上实际要支付的首期价格。", money, [
        (FIRST_PRICE + PRICE, price_in_cents),
        (r"单月\s*(?:价格|价)?\s*" + PRICE, price_in_cents),
        (FIRST_PRICE + "免费", 0),
    ]),
    "renewal_price": ("续费价格", "请补充优惠结束后的续费价格。", money, [
        (RENEWAL_PRICE + r"(?:每月\s*)?" + PRICE, price_in_cents),
    ]),
    "cycle": ("计费周期", "请补充每次扣费覆盖多久。", str, [
        (r"单月|连续包月|按月(?:计费|扣费|续费)|次月起\s*每月|续费(?:价格|价)?\s*[:：为]?\s*每月|[\d元]\s*[/／]\s*月", "按月"),
        (r"连续包年|按年(?:计费|扣费|续费)|每年(?:续费|扣费|扣款)|续费(?:价格|价)?\s*[:：为]?\s*每年|[\d元]\s*[/／]\s*年", "按年"),
        (r"连续包季|按季(?:度)?(?:计费|扣费|续费)|续费(?:价格|价)?\s*[:：为]?\s*每季|[\d元]\s*[/／]\s*季", "按季"),
        (r"连续包周|按周(?:计费|扣费|续费)|续费(?:价格|价)?\s*[:：为]?\s*每周|[\d元]\s*[/／]\s*周", "按周"),
    ]),
    "auto_renewal": ("套餐续费规则", "请补充方案到期后会自动扣费还是需要手动续费。",
        lambda value: "会自动续费" if value else "不会自动续费", [
        (r"(?:^|[，,：:]\s*|(?:套餐|方案)为)连续包(?:月|年|季|周)|(?:默认(?:开启)?|到期(?:后)?|期满(?:后)?|系统会)\s*自动(?:续费|扣费|扣款)", True),
        (r"(?:到期(?:后)?\s*)?(?:不(?:会)?自动续费|不(?:会)?自动扣费)|需(?:要)?手动续费|非自动续费", False),
    ]),
    "minimum": ("最低订阅期限", "请补充是否必须连续订阅若干个月。", display_minimum, [
        (r"(?:无|不设)\s*" + MINIMUM, 0),
        (MINIMUM + r"\s*(?:为|[:：])?\s*(?P<number>[1-9][0-9]{0,2})\s*(?:个)?月", number),
    ]),
    "cutoff": ("取消截止时间", "请补充最晚何时关闭续费，才能避免下一次扣费。", display_cutoff, [
        (r"(?:下次|下一次)(?:自动)?扣[费款]前\s*(?:至少\s*)?" + HOURS + r"\s*(?:取消|关闭)(?:自动续费)?", number),
        (r"(?:下次|下一次)(?:自动)?扣[费款]前\s*(?:取消|关闭)(?:自动续费)?", 0),
    ]),
    "after_cancel": ("取消后的扣费", "请补充关闭续费后，下一期是否还会扣费。",
        lambda value: "下期仍会扣费" if value else "下期停止扣费", [
        (r"(?:关闭|取消)(?:自动续费)?后[，,\s]*(?:下期|下一期)(?:起)?(?:不(?:再)?(?:扣费|扣款|续费)|停止扣费)", False),
        (r"(?:关闭|取消)(?:自动续费)?后[，,\s]*(?:下期|下一期)(?:仍(?:然)?会|仍将)(?:扣费|扣款|续费)", True),
    ]),
}

# A conditional or range-based price requires more information than this parser can recover.
PRICE_QUALIFIER = re.compile(r"低至|最低价|约\s*(?:¥|￥|\d)|(?:元|¥\s*\d+|￥\s*\d+)\s*起|仅限|以.{0,12}为准")
EXTRA_COST = re.compile(r"(?:提前取消|提前解约).{0,24}(?:违约金|手续费|补差价)|(?:另收|额外收取).{0,12}(?:费用|元)")
TIERED_PRICING = re.compile(r"前\s*[2-9二两三四五六七八九十]\s*(?:个)?月|第\s*(?:[3-9]|[1-9]\d+|[三四五六七八九十])\s*(?:个)?月起")


def read_clauses(materials):
    for source, material in materials:
        for clause in re.split(r"[。；;！？!?\n]+", material):
            if clause.strip():
                yield source, clause.strip()


def add_evidence(candidates, value, evidence):
    sources = candidates.setdefault(value, [])
    if evidence not in sources:
        sources.append(evidence)


def extract(field, clauses):
    patterns = FIELDS[field][3]
    candidates = {}
    for source, clause in clauses:
        if field in ("first_price", "renewal_price") and PRICE_QUALIFIER.search(clause):
            continue
        for pattern, decode in patterns:
            for match in re.finditer(pattern, clause):
                value = decode(match) if callable(decode) else decode
                # Keep the surrounding sentence, including any nearby qualifications.
                quote = clause if len(clause) <= 160 else match.group().strip()
                add_evidence(candidates, value, {"source": source, "quote": quote})
    return candidates


def summarize(field, candidates):
    label, question, format_value, _ = FIELDS[field]
    values = []
    for value, sources in candidates.items():
        groups = {}
        for source in sources:
            groups.setdefault(display_evidence(format_value(value), source, field), []).append(source)
        values.extend({"text": text, "sources": group[:5]} for text, group in groups.items())
    if len(candidates) == 1:
        value, sources = next(iter(candidates.items()))
        status = "review" if all(source.get("requires_review") for source in sources) else "found"
        return {"label": label, "status": status, "values": values}, value
    if values:
        question = f"读到的{label}有差异。请核对原文、适用套餐、购买渠道和条款版本。"
    return {
        "label": label,
        "status": "conflict" if values else "missing",
        "values": values,
        "question": question,
    }, None


def estimate(months, values, questions, *, example=False):
    if questions:
        return None

    billed_months = max(months, values["minimum"], 1)
    first, renewal = values["first_price"], values["renewal_price"]
    renewal = 0 if renewal is None else renewal
    total = first + (billed_months - 1) * renewal
    notes = [f"按月计费，首月 {money(first)}。"]
    if values["renewal_price"] is not None:
        notes[0] = f"按月计费。首月 {money(first)}，之后每月 {money(renewal)}，假设价格在测算期内不变。"
    if billed_months > months:
        duration = f"计划使用 {months} 个月，" if not example else ""
        notes.append(f"{duration}条款写明至少订阅 {billed_months} 个月。")

    extra_period = None
    if values["auto_renewal"]:
        notes.append(f"在应结束的那一期，需在{display_cutoff(values['cutoff'])}关闭自动续费。")
        extra_period = money(total + renewal)
    elif billed_months > 1:
        notes.append("按所示续费价手动续至计划期满。")
    return {
        "months": billed_months,
        "amount": money(total),
        "formula": f"{money(first)} + {billed_months - 1} × {money(renewal)}" if billed_months > 1 else money(first),
        "extra_period": extra_period,
        "notes": notes,
    }


def validate_months(months):
    if type(months) is not int or not 1 <= months <= 24:
        raise ValueError("计划使用时长应为 1 到 24 个月的整数。")


def analyze(offer, terms, months):
    validate_months(months)
    if not isinstance(offer, str) or not offer.strip():
        raise ValueError("请粘贴开通页面的订阅价格和条款。")
    if not isinstance(terms, str) or len(offer) > MAX_TEXT or len(terms) > MAX_TEXT:
        raise ValueError("开通页面和补充条款各限 8000 字。")
    return check_conditions((("开通页面", offer), ("补充条款", terms)), months)


def check_conditions(text_materials, months, extracted=(), cautions=(), *, example=False, extract_rules=True, calculate_cost=True):
    """Compare rule and model candidates, preserving differences across sources."""
    clauses = list(read_clauses(text_materials))
    candidates = {field: extract(field, clauses) if extract_rules else {} for field in FIELDS}
    for field, value, source in extracted:
        add_evidence(candidates[field], value, source)
    readings = {field: summarize(field, entries) for field, entries in candidates.items()}
    values = {field: value for field, (_, value) in readings.items()}
    optional = set()
    if values["auto_renewal"] is False:
        optional.update(("cutoff", "after_cancel"))
        if months == 1 and values["minimum"] in (0, 1):
            optional.add("renewal_price")

    questions = []
    questions.extend(cost_scope_questions(extracted))
    for field, (result, _) in readings.items():
        result["field"] = field
        if result["status"] in ("found", "review"):
            continue
        if field in optional and result["status"] == "missing":
            result["status"] = "not_applicable"
        else:
            questions.append(result["question"])

    if values["cycle"] and values["cycle"] != "按月":
        questions.append("当前测算适用于按月计费的方案。请确认所选方案的计费周期。")
    if values["after_cancel"] is True:
        questions.append("条款写明关闭后下一期仍会扣费。请核对扣费原因和终止时间。")
    if any(EXTRA_COST.search(clause) for _, clause in clauses):
        questions.append("材料中提到了额外费用，请核对适用条件和金额后再判断总费用。")
    if any(TIERED_PRICING.search(clause) for _, clause in clauses):
        questions.append("材料中有多期优惠或分阶段价格，请核对各期的实际扣费。")
    questions.extend(caution["message"] for caution in cautions)
    questions = list(dict.fromkeys(questions))

    return {
        "months": months,
        "facts": [result for result, _ in readings.values()],
        "questions": questions,
        "estimate": estimate(months, values, questions, example=example) if calculate_cost else None,
    }
