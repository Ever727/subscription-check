"""Turn-local document corrections. Never registered as a public tool."""
import re

from .reviewer import prepare
from .tools import REF, STR, array, enum, obj, validate


DOCUMENT_GAPS = ("agreement_version", "date")
_CLAIM = obj({"text": STR, "refs": array(REF)}, ("text", "refs"))


class InvalidRepairEvidence(ValueError):
    """Diagnostics refer to the requested slots, never temporary packet indices."""
    def __init__(self, invalid, targets):
        super().__init__("invalid_repair_evidence")
        self.failures = [{"target": targets[int(key[1:]) - 1], "issue": invalid.codes[key],
                          **invalid.details.get(key, {})} for key in invalid if key.startswith("C")]


def parse_repairs(value, targets, *, omittable=()):
    """Validate the complete response before applying any target."""
    if (not isinstance(targets, list) or not 1 <= len(targets) <= 24
            or not all(isinstance(t, str) and re.fullmatch(r"r1\.C(?:[1-9]|1\d|2[0-4])", t)
                       for t in targets) or len(set(targets)) != len(targets)):
        raise ValueError("invalid_targets")
    if (not isinstance(omittable, (tuple, list)) or any(key not in targets for key in omittable)
            or len(set(omittable)) != len(omittable)):
        raise ValueError("invalid_omission_targets")
    entry = obj({"target": enum(targets), "gap": enum(DOCUMENT_GAPS),
                 "claim": _CLAIM, "omit": enum(["date"])}, ["target"])
    validate(value, obj({"repairs": array(entry)}, ["repairs"]))
    indexed = {}
    for item in value["repairs"]:
        if len(item) != 2 or item["target"] in indexed:
            raise ValueError("invalid_repair")
        if "omit" in item and item["target"] not in omittable:
            raise ValueError("unauthorized_omission")
        if "claim" in item:
            claim = item["claim"]
            if (len(claim["text"]) > 650 or not 1 <= len(claim["refs"]) <= 10
                    or any(len(ref["quote"]) > 600 or len(ref.get("region", "")) > 100
                           for ref in claim["refs"])):
                raise ValueError("invalid_repair_claim")
        indexed[item["target"]] = item
    if set(indexed) != set(targets):
        raise ValueError("missing_target")
    return indexed


# Conservative vetoes on dropping a date. A match never asserts an account date.
_CALENDAR_GOAL = re.compile(
    r"几[月号日点]|哪(?:一)?[天日]|(?:具体|准确|确切|精确)(?:的)?.{0,6}(?:日期|时间|时刻|日子|日历|日|几点)"
    r"|(?:本|这|下)周末|今晚|明天|月底|下个月|\d{1,2}月\d{1,2}[日号]|\d{4}[-/]\d{1,2}[-/]\d{1,2}")
_DATE_DETAIL = re.compile(r"到期日|扣款日|扣费日|续费日|几号|几点|具体日期|到期时刻|账单周期")
_BILLING_TIME = r"(?:到期|扣款|扣费|续费|账期|账单周期|几号|几点|具体日期)"
_ASK_DATE = re.compile(rf"(?:提供|告诉|补充|请问|还需|需核对)[^。！？]{{0,30}}{_BILLING_TIME}"
                       rf"|{_BILLING_TIME}[^。！？]{{0,20}}[?？]")


def document_plan(draft, items, failures, request):
    """Separate a rejected optional date from claim edits. Keep original review IDs."""
    questions = {i["id"]: i for i in items if "field" in i}
    withdrawn = []
    claims = []
    for failure in failures:
        question = questions.get(failure["id"])
        if question is None:
            claims.append(failure)
        elif (question["field"] == "date" and failure["issue"] == "INSUFFICIENT"
              and failure.get("need") is None and not _CALENDAR_GOAL.search(request)
              and not any(f.get("need") == "date" for f in failures)):
            withdrawn.append({"target": question["claim_ref"], "field": "date"})
        else:
            return None
    if not claims:
        return ([], withdrawn) if withdrawn else None
    version_kept = any(q["field"] == "agreement_version" for q in questions.values())
    if not any(f["issue"] == "document_count_mismatch" or f.get("need") == "agreement_version"
               or (withdrawn and version_kept and f["issue"] == "CONFLICTING") for f in claims):
        return None
    problems = []
    for f in claims:
        key = f["id"]
        if not key.startswith("C") or f["issue"] not in ("document_count_mismatch", "INSUFFICIENT", "CONFLICTING"):
            return None
        claim = draft["claims"][int(key[1:]) - 1]
        if "calculation" in claim or f.get("need") not in (None, *DOCUMENT_GAPS):
            return None
        # Never copy reviewer-supplied opposing excerpts to the primary agent.
        detail = {k: f[k] for k in ("issue", "required_documents", "actual_documents",
                                     "document_ids", "hint", "need") if f.get(k) is not None}
        if withdrawn and f["issue"] == "document_count_mismatch":
            detail["hint"] = "用户原话不计入文档数。逐份补齐相关原文，不得重新索要日期。"
            if _DATE_DETAIL.search(claim["text"]):
                detail["allow_omit"] = "date"
        problems.append({"target": "r1." + key, "previous": claim, **detail})
    return problems, withdrawn


def merge_repairs(ledger, items, problems, edits, templates, withdrawn=(), *, billing=False):
    """Keep the original wire slots. Return a fresh, still unapproved review packet."""
    order = [p["target"] for p in problems]
    excluded = {w["field"] for w in withdrawn}
    kept = [item for item in items if item["claim_ref"] not in edits and item.get("field") not in excluded]
    fields = {item["field"]: item for item in kept if "field" in item}
    survivors = [item for item in kept if "field" not in item]
    new = [t for t in order if "claim" in edits[t]]
    changes = []
    for p in problems:
        target = p["target"]
        edit = edits[target]
        change = {"target": target, "issue": p["issue"]}
        if "omit" in edit:
            if edit["omit"] not in excluded or p.get("allow_omit") != edit["omit"]:
                raise ValueError("unauthorized_omission")
            change["omit"] = edit["omit"]
        elif "gap" in edit:
            field = edit["gap"]
            if "allow_omit" in p or field in excluded or (p.get("need") and p["need"] != field) or (
                    p["issue"] == "CONFLICTING" and field != "agreement_version"):
                raise ValueError("unrelated_gap")
            fields.setdefault(field, None)
            change["gap"] = field
        else:
            if "date" in excluded and _ASK_DATE.search("".join(edit["claim"]["text"].split())):
                raise ValueError("withdrawn_date_request")
            change["replacement"] = "r2." + target.split(".")[1]
        changes.append(change)
    if "agreement_version" in fields:
        fields.pop("terms", None)
    added = [key for key, old in fields.items() if old is None]
    proposed = {"claims": [edits[t]["claim"] for t in new],
                "gaps": [templates[key] for key in added]}
    if new or added:
        candidates, invalid = prepare(ledger, proposed, billing=billing)
        if invalid:
            raise InvalidRepairEvidence(invalid, new)
        existing = {"".join(item["text"].split()) for item in survivors}
        last_gap = max((int(i["id"][1:]) for i in items if "field" in i), default=0)
        for candidate in candidates:
            index = int(candidate["id"][1:]) - 1
            if candidate["id"].startswith("C"):
                text = "".join(candidate["text"].split())
                if text in existing:
                    raise ValueError("repeated_claim")
                existing.add(text)
                key = new[index].split(".")[1]
                survivors.append(candidate)
            else:
                key = f"G{last_gap+index+1}"
                candidate["field"] = added[index]
                fields[added[index]] = candidate
            candidate.update(id=key, revision=2, claim_ref="r2." + key)
    survivors.sort(key=lambda item: int(item["id"][1:]))
    return [*survivors, *fields.values()], changes


_COMMON = (
    "现在只修订 problems 指定的句子，保留项由系统合并。仅返回一个 JSON 对象，唯一字段 repairs 为数组。"
    "每个 target 原样返回一次，顺序任意。每项只选一种格式："
    '{"target":"原编号","claim":{"text":"补证后的结论","refs":[{"id":"原件编号","quote":"连续原文"}]}}'
    ' 或 {"target":"原编号","gap":"agreement_version"}。'
    "同时引用多份文档要逐份给出支持该句的相关片段，用户原话不能计作文档。"
    "不得用追问代替已有充分依据的回答。不得重写保留项、添加编号、单位计算、操作建议或工具调用。"
    "已问过的字段会合并。"
)

INSTRUCTION = _COMMON + (
    "若原句只需澄清，或先前已答明冲突而该句又擅自选边，可用 gap 代替，"
    "仅限 agreement_version（签约适用版本）或 date（具体账期日期）。"
)

WITHDRAWAL_INSTRUCTION = _COMMON + (
    "withdrawn_gaps 是已撤下的问题，不能通过 gap 或正文重新提出。"
    "标有 allow_omit 的目标不能改为 gap。若该句只涉及多余的日期换算且原问已有答复，选择"
    '{"target":"原编号","omit":"date"}。否则补足引文。其他目标不可省略。'
    "若已说明版本冲突而某句又擅自选边，可改为追问适用版本。gap 只允许 agreement_version。"
)
