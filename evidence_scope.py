"""Keep qualifications attached to evidence, displays and later-turn context."""

import re


TRIAL = re.compile(r"试用|体验期|free trial|trial (?:period|subscription)", re.I)
QUALIFIED = re.compile(r"如果|假如|若(?:您|你|用户)|试用|体验期|仅限|仅适用|新用户|新客|学生|指定地区|中国大陆|美国地区|\bif\b|\bwhen\b|free trial|trial period|new subscribers|students? only|only available", re.I)
SCOPE_LIMIT = re.compile(r"资格|符合|满足|优惠券|限定|适用于|适用对象|通过.{0,40}(?:购买|订阅)|付费用户|地区|美国|英国|欧盟|\b(?:eligible|eligibility|residents?|United States|United Kingdom|EU|US|UK)\b|purchased (?:on|through|via)|subscribed (?:on|through|via)", re.I)


def source_quote(text, quote):
    """Recover original whitespace; never join separated passages or rewrite words."""
    if quote in text:
        return quote
    characters = [(index, char) for index, char in enumerate(text) if not char.isspace()]
    needle = "".join(quote.split())
    position = "".join(char for _, char in characters).find(needle) if needle else -1
    if position < 0:
        return None
    start, end = characters[position][0], characters[position + len(needle) - 1][0] + 1
    return text[start:end] if end - start <= 500 else None


def surrounding_quote(text, quote):
    """Restore an omitted qualification from the same bounded sentence."""
    position = text.find(quote)
    if position < 0:
        return quote
    start = max(text.rfind(mark, 0, position) for mark in "。！!\n") + 1
    end = position + len(quote)
    stops = [text.find(mark, end) for mark in "。！!\n"]
    stops = [value for value in stops if value >= 0]
    end = min(stops) + 1 if stops else len(text)
    sentence = text[start:end].strip()
    if len(sentence) <= 500 and "[…]" not in sentence and QUALIFIED.search(sentence):
        return sentence
    return quote


def annotate_scope(evidence):
    evidence = dict(evidence)
    quote = evidence.get("quote", "")
    scope = evidence.get("scope_quote", "")
    text = scope + "\n" + quote
    # A model may repeat a product/plan heading in scope_quote. Preserve that
    # context in the citation without inventing an eligibility check for it.
    evidence.pop("conditional", None)
    if QUALIFIED.search(text) or SCOPE_LIMIT.search(scope):
        evidence["conditional"] = True
        evidence["scope_quote"] = scope or quote
    if TRIAL.search(text):
        evidence["cutoff_anchor"] = "trial"
    return evidence


def display_evidence(default, evidence, field):
    evidence = annotate_scope(evidence)
    if field == "cutoff" and evidence.get("cutoff_anchor") == "trial":
        # Use the whole supported sentence rather than changing a trial deadline
        # into a general next-charge deadline, even for previously saved turns.
        default = evidence["quote"]
    if evidence.get("conditional"):
        scope = evidence.get("scope_quote", "")
        if scope and scope not in default:
            return default + "\n适用条件原文：" + scope
        if default != evidence.get("quote"):
            return default + "（有适用条件）"
    return default


def cost_scope_questions(findings):
    questions = []
    for field, _, source in findings:
        evidence = annotate_scope(source)
        if field == "cutoff" and evidence.get("cutoff_anchor") == "trial":
            questions.append("取消期限依据针对试用订阅，不能直接用于普通付费周期的费用测算。")
        elif evidence.get("conditional") and evidence.get("requires_review"):
            questions.append("部分条款有适用条件，请先核对是否适用于当前套餐和资格。")
    return list(dict.fromkeys(questions))
