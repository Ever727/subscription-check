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


def parse_repairs(value, targets):
    """Validate the complete response before applying any target."""
    if (not isinstance(targets, list) or not 1 <= len(targets) <= 24
            or not all(isinstance(t, str) and re.fullmatch(r"r1\.C(?:[1-9]|1\d|2[0-4])", t)
                       for t in targets) or len(set(targets)) != len(targets)):
        raise ValueError("invalid_targets")
    entry = obj({"target": enum(targets), "gap": enum(DOCUMENT_GAPS), "claim": _CLAIM}, ["target"])
    validate(value, obj({"repairs": array(entry)}, ["repairs"]))
    indexed = {}
    for item in value["repairs"]:
        if len(item) != 2 or item["target"] in indexed:
            raise ValueError("invalid_repair")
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


def document_problems(draft, failures):
    """Only permit local action on an identified document or agreement issue."""
    if not any(f["issue"] == "document_count_mismatch" or f.get("need") == "agreement_version"
               for f in failures):
        return []
    problems = []
    for f in failures:
        key = f["id"]
        if not key.startswith("C") or f["issue"] not in ("document_count_mismatch", "INSUFFICIENT", "CONFLICTING"):
            return []
        claim = draft["claims"][int(key[1:]) - 1]
        if "calculation" in claim or f.get("need") not in (None, *DOCUMENT_GAPS):
            return []
        # Never copy reviewer-supplied opposing excerpts to the primary agent.
        detail = {k: f[k] for k in ("issue", "required_documents", "actual_documents",
                                     "document_ids", "hint", "need") if f.get(k) is not None}
        problems.append({"target": "r1." + key, "previous": claim, **detail})
    return problems


def merge_repairs(ledger, items, problems, edits, templates):
    """Keep the original wire slots. Return a fresh, still unapproved review packet."""
    order = [p["target"] for p in problems]
    kept = [item for item in items if item["claim_ref"] not in edits]
    fields = {item["field"]: item for item in kept if "field" in item}
    survivors = [item for item in kept if "field" not in item]
    new = [t for t in order if "claim" in edits[t]]
    changes = []
    for p in problems:
        target = p["target"]
        edit = edits[target]
        change = {"target": target, "issue": p["issue"]}
        if "gap" in edit:
            field = edit["gap"]
            if (p.get("need") and p["need"] != field) or (
                    p["issue"] == "CONFLICTING" and field != "agreement_version"):
                raise ValueError("unrelated_gap")
            fields.setdefault(field, None)
            change["gap"] = field
        else:
            change["replacement"] = "r2." + target.split(".")[1]
        changes.append(change)
    if "agreement_version" in fields:
        fields.pop("terms", None)
    added = [key for key, old in fields.items() if old is None]
    proposed = {"claims": [edits[t]["claim"] for t in new],
                "gaps": [templates[key] for key in added]}
    if new or added:
        candidates, invalid = prepare(ledger, proposed)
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


INSTRUCTION = (
    "现在只修订 problems 指定的句子，保留项由系统合并。仅返回一个 JSON 对象，唯一字段 repairs 为数组。"
    "每个 target 原样返回一次，顺序任意。每项只选一种格式："
    '{"target":"原编号","claim":{"text":"补证后的结论","refs":[{"id":"原件编号","quote":"连续原文"}]}}'
    ' 或 {"target":"原编号","gap":"agreement_version"}。'
    "同时引用多份文档要逐份给出支持该句的相关片段，用户原话不能计作文档。"
    "若原句只需澄清，或先前已答明冲突而该句又擅自选边，可用 gap 代替，"
    "仅限 agreement_version（签约适用版本）或 date（具体账期日期），已问过的字段会合并。"
    "不得用追问代替已有充分依据的回答。不得重写保留项、添加编号、单位计算、操作建议或工具调用。"
)
