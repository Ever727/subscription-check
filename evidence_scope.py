"""Keep qualifications attached to evidence, displays and later-turn context."""

import re


TRIAL = re.compile(r"试用|体验期|free trial|trial (?:period|subscription)", re.I)
QUALIFIED = re.compile(r"试用|体验期|仅限|仅适用|新用户|新客|学生|指定地区|中国大陆|美国地区|free trial|trial period|new subscribers|students? only|only available", re.I)


def surrounding_quote(text, quote):
    """Restore an omitted qualification from the same bounded sentence."""
    position = text.find(quote)
    if position < 0:
        return quote
    start = max(text.rfind(mark, 0, position) for mark in "。；;！!\n") + 1
    end = position + len(quote)
    stops = [text.find(mark, end) for mark in "。；;！!\n"]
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
    if QUALIFIED.search(text):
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
        return evidence.get("scope_quote") or evidence["quote"]
    if evidence.get("conditional"):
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
