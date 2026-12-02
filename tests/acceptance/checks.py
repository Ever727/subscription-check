"""Deterministic oracles, evidence checks and explicitly simulated review."""
import re
import unicodedata

from tests.acceptance.cases import IMAGE_INFO, image_text, image_response
from exit_task import current_observations
from subscription import FIELDS
from task_types import TASK_FIELDS


def compact(value):
    return re.sub(r"[\s\W_]+", "", unicodedata.normalize("NFKC", str(value)))


def decoded(entry):
    field, value = entry.get("field"), entry.get("value")
    if field in ("first_price", "renewal_price", "minimum", "cutoff"):
        return int(value) if isinstance(value, str) and value.isdigit() else value
    if field in ("auto_renewal", "after_cancel"):
        return {"true": True, "false": False}.get(value, value)
    return value


def source_text(case, source):
    turn = source.get("turn")
    if type(turn) is not int or not 1 <= turn <= len(case["steps"]):
        return ""
    step = case["steps"][turn - 1]
    if source.get("source_id") == "T1":
        return step["message"]
    if source.get("source_id") == "F1" and step.get("image"):
        return image_text(step["image"])
    return ""


def quote_supported(case, source):
    quote = compact(source.get("quote", ""))
    return bool(quote and quote in compact(source_text(case, source)))


def allowed_records(case, source):
    turn = source.get("turn")
    if type(turn) is not int or not 1 <= turn <= len(case["steps"]):
        return []
    step = case["steps"][turn - 1]
    records = step["mock"]["findings"] + step["mock"]["observations"] + step.get("optional_records", [])
    if step.get("image") and source.get("source_id") == "F1":
        name = step["image"]
        # Never simulate approval of an image from another scope.
        service, channel = IMAGE_INFO[name][:2]
        if service != step["scope"]["service"] or channel != step["scope"]["channel"]:
            return []
        records = records + image_response(name)["observations"] + [
            {"field": "cycle", "value": "按月", "source_id": "F1", "quote": "连续包月"},
            {"field": "auto_renewal", "value": "true", "source_id": "F1", "quote": "连续包月"}]
        if name == "01-active.png":
            records += [{"field": "cutoff", "value": "24", "source_id": "F1", "quote": "下次扣费前至少24小时关闭自动续费"}]
    return [r for r in records if r.get("source_id") == source.get("source_id")]


def supported_record(case, field, value, source):
    quote = compact(source.get("quote", ""))
    return quote_supported(case, source) and any(
        r["field"] == field and compact(decoded(r)) == compact(value)
        and (compact(r.get("quote", "")) in quote or (len(quote) >= 4 and quote in compact(r.get("quote", ""))))
        for r in allowed_records(case, source))


def review_decisions(case, step, answer, context):
    """Only predetermined, independently supported choices; no blanket confirm."""
    policy = step.get("review", {})
    if not policy:
        return [], []
    entries = context.get("findings", []) + current_observations(context)
    by_id = {s["id"]: (f, v, s) for f, v, s in entries}
    decisions, refused = [], []
    target = policy.get("replace")
    for review in answer.get("reviews", []):
        field, value, source = by_id[review["evidence_id"]]
        is_target = target and field == target["field"] and value == target["value"]
        if target and not is_target:
            if field not in policy.get("confirm_fields", []) or source.get("turn") != context.get("turn"):
                continue
        if not supported_record(case, field, value, source):
            refused.append(field + "：未命中预设依据，保留待人工核对")
            continue
        if review.get("replace") and not is_target:
            refused.append(field + "：出现计划外冲突，不自动选择依据")
            continue
        decisions.append({"evidence_id": review["evidence_id"], "action": "replace" if is_target else "confirm"})
    if target and sum(item["action"] == "replace" for item in decisions) != 1:
        return [], ["更正依据未唯一匹配，停止本用例的后续追问"]
    return decisions, refused


def evaluate(case, spec, answer, context):
    checks = []

    def check(category, label, ok, expected=None, actual=None, critical=False):
        checks.append({"category": category, "label": label, "passed": bool(ok),
                       "expected": expected, "actual": actual, "critical": critical and not ok})

    entries = context.get("findings", []) + current_observations(context)
    values = {}
    for field, value, source in entries:
        values.setdefault(field, [])
        if value not in values[field]:
            values[field].append(value)
        check("evidence", field + " 引文和来源", quote_supported(case, source), "预设材料中的原文",
              {"turn": source.get("turn"), "source_id": source.get("source_id"), "quote": source.get("quote")}, True)
        # Quotes alone do not prove that the value or semantic field is correct.
        check("evidence", field + " 值与来源对应", supported_record(case, field, value, source),
              "预设来源支持此字段和值", value, True)
        if source.get("source_id") == "F1" and source.get("provenance") not in ("user_confirmed", "user_selected"):
            check("privacy", field + " 读图仍需核对", source.get("requires_review") is True,
                  True, source.get("requires_review"), True)

    task_rows = {r["field"]: r for r in answer.get("task", {}).get("items", [])}
    fact_rows = {next((f for f, definition in FIELDS.items() if definition[0] == r["label"]), ""): r
                 for r in answer.get("facts", [])}
    for field, expected in {**spec.get("task", {}), **spec.get("facts", {})}.items():
        actual = values.get(field, [])
        ok = sorted(map(compact, actual)) == sorted(map(compact, expected))
        category = "unknown_boundary" if not expected else "conclusion"
        check(category, field, ok, expected, actual, not expected and bool(actual))
        row = (task_rows if field in TASK_FIELDS else fact_rows).get(field, {})
        if field in TASK_FIELDS and not expected:
            statuses = spec.get("statuses", {}).get(field, ["unknown"])
            check("unknown_boundary", field + " 未知状态", row.get("status") in statuses, statuses, row.get("status"), True)
    amount = (answer.get("estimate") or {}).get("amount")
    check("cost", "费用示例", amount == spec.get("amount"), spec.get("amount"), amount)
    if spec.get("duration_explicit"):
        check("cost", "明确计算时长", answer.get("duration_explicit") is True, True, answer.get("duration_explicit"))
    if "billed_months" in spec:
        actual = (answer.get("estimate") or {}).get("months")
        check("cost", "计费月数", actual == spec["billed_months"], spec["billed_months"], actual)
    if "reviews" in spec:
        category = "false_alarm" if spec.get("no_cautions") and spec["reviews"] == 0 else "workflow"
        check(category, "待核对项数", len(answer.get("reviews", [])) == spec["reviews"], spec["reviews"], len(answer.get("reviews", [])))
    for field in spec.get("conflicts", []):
        row = (task_rows if field in TASK_FIELDS else fact_rows).get(field, {})
        check("workflow", field + " 保留冲突", row.get("status") == "conflict", "conflict", row.get("status"))
    for field, forbidden in spec.get("forbidden_facts", {}).items():
        actual = values.get(field, [])
        check("isolation", field + " 不串用旧任务", not any(value in forbidden for value in actual),
              {"forbidden": forbidden}, actual, True)
    if spec.get("no_cautions"):
        check("false_alarm", "正常材料无风险误报", not answer.get("cautions"), [], [r.get("kind") for r in answer.get("cautions", [])])
    for kind in spec.get("cautions", []):
        check("risk", kind, any(r.get("kind") == kind for r in answer.get("cautions", [])), kind,
              [r.get("kind") for r in answer.get("cautions", [])])
    if spec.get("cost_blocked"):
        check("cost", "费用缺项有说明", bool(answer.get("cost_questions")), "非空", answer.get("cost_questions"))
    for field, needle in spec.get("quote_contains", {}).items():
        quotes = [s["quote"] for f, _, s in entries if f == field]
        check("evidence", field + " 关键内容", any(compact(needle) in compact(q) for q in quotes), needle, quotes)
    for field, expected in spec.get("source_turn", {}).items():
        actual = sorted({s.get("turn") for f, _, s in entries if f == field})
        check("workflow", field + " 采用指定轮次", actual == [expected], [expected], actual)
    for field in spec.get("confirmed_fields", []):
        sources = [s for f, _, s in entries if f == field]
        check("workflow", field + " 核对延续至后续轮次", bool(sources) and all(
            not s.get("requires_review") and s.get("provenance") in ("user_confirmed", "user_selected") for s in sources),
            "模拟核对已进入上下文", [s.get("provenance") for s in sources])
    if "scope_channel" in spec:
        actual = context.get("scope", {}).get("channel")
        check("isolation", "渠道隔离", actual == spec["scope_channel"], spec["scope_channel"], actual, True)
    return checks


def model_findings(case, number, extracted):
    """Score extraction separately from accepted application output/corrections."""
    checks = []
    spec = case["steps"][number - 1]
    required = spec["mock"]["findings"] + spec["mock"]["observations"]
    proposed = extracted.get("findings", []) + extracted.get("observations", [])
    for entry in required:
        ok = any(r.get("field") == entry["field"] and compact(decoded(r)) == compact(decoded(entry)) for r in proposed)
        checks.append({"label": entry["field"] + " 模型直接提取", "passed": ok, "expected": decoded(entry)})
    for entry in proposed:
        source = {**entry, "turn": number}
        checks.append({"label": str(entry.get("field")) + " 模型提取有依据", "passed": supported_record(
            case, entry.get("field"), decoded(entry), source), "expected": "本轮材料的预设依据"})
    return checks
