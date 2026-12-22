"""Normalize schema-checked plan arguments without selecting new evidence or prices."""
from copy import deepcopy
import re

from calculator import decimal_value
from .billing import _FIRST, _FREE, _bounded_rate, user_horizon
from .evidence import EvidenceError, figures


class PlanInputError(EvidenceError):
    """The first error drives legacy dispatch. The others fit in the same observation."""
    def __init__(self, errors):
        self.errors = errors[:4]
        first = self.errors[0]
        super().__init__(first["code"], first["message"], first["path"])


_TIME = {"months", "years", "periods"}
_UNITS = {"horizon": _TIME, "stage": _TIME, "price": {"money"}, "quantity": {"count"}}
_ALTERNATIVE = re.compile(r"还是|或(?:者)?|尚未决定|还没(?:想好|决定|选)|待定|不确定|二选一|任选")
_NOT_SELECTED = re.compile(r"不(?:是|按|想|打算|准备|要|会|采用|选择|使用|用|订)|并非|未选择|没有选择|不再|而非")
_REPORTED = re.compile(r"(?:页面|条款|原文|广告|示例|材料|客服|朋友)(?:上|中)?(?:说|建议|写|显示|载明|要求|[：:])"
                       r"|据说|转述|听说|例如|比如|[「『“《>]")
_HYPOTHESIS = re.compile(r"如果|假如|假设|假定|若(?:我|是|要|按|使用|开通|新开)")
_LIMITED = re.compile(r"(?:体验价|优惠价|试用期|优惠期|免费期|起始阶段|前|限时)\s*(?:仅限|持续|为)?\s*"
                      r"[一二两三四五六七八九十\d]+\s*(?:个?月|年)")
_FOLLOWING = re.compile(r"(?:第\s*[一二两三四五六七八九十\d]+\s*个?[月年]起|之后|到期后|期满后|后续|此后|接着|随后)"
                        r"\s*(?:改为|恢复)?\s*(?:每月|月费|每年|年费|按标准价)")


def _links(item, path=""):
    for field in ("coverage_refs", "condition_refs", "scope_refs"):
        for i, key in enumerate(item.get(field, [])):
            yield key, "source", f"{path}{field}[{i}]"


def _references(plan):
    # Paths always refer to schema fields and array positions, never user-supplied keys.
    yield plan["horizon"], "horizon", "horizon"
    yield from _links(plan)
    for i, charge in enumerate(plan["charges"]):
        base = f"charges[{i}]"
        for field in ("price", "quantity", "event"):
            if field in charge:
                yield charge[field], "source" if field == "event" else field, f"{base}.{field}"
        yield from _links(charge, base + ".")
        for j, stage in enumerate(charge.get("stages", [])):
            prefix = f"{base}.stages[{j}]."
            if "duration_ref" in stage:
                yield stage["duration_ref"], "stage", prefix + "duration_ref"
            yield stage["price"], "price", prefix + "price"
            yield from _links(stage, prefix)


def _uncertain(text, start, end, role, goal):
    """Inspect the surrounding source, so a clipped quote cannot drop 'not' or 'or'."""
    left = re.split(r"[。；;！？!?\n]", text[max(0, start - 100):start])[-1]
    right = re.split(r"[。；;！？!?\n]", text[end:end + 100])[0]
    before = re.split(r"[,，]", left)[-1]
    after = re.split(r"[,，]", right)[0]
    if (re.search(r"[\-−~～—至到]\s*$", before) or re.match(r"\s*(?:个?月|年|元|席)?\s*[\-−~～—至到]\s*\d", after)
            or _NOT_SELECTED.search(before) or re.search(r"已取消|不是|已作废", after)):
        return True
    if role in ("horizon", "quantity"):
        # A separate question about eligibility does not invalidate a definite duration.
        return (_ALTERNATIVE.search(before + after) or _REPORTED.search(before)
                or (goal != "scenario" and _HYPOTHESIS.search(left))
                or re.search(r"至少|最多|不超过|大概|大约|约为|最低|承诺期|有效期|服务期|使用期限为", before)
                or re.match(r"\s*(?:个?月|年|席|人)(?:左右|以上|以下|以内|起订)", after))
    return _ALTERNATIVE.search(before + after)


def _duration_problem(ledger, goal, selected_horizons=None):
    # Offer source IDs to the model only. Never substitute an unrelated user quotation.
    choices = []
    for key, row in ledger.records.items():
        if selected_horizons is not None and row["historical"]:
            if row["kind"] == "user" and any(item[0] == key for item in selected_horizons):
                choices.append(key)
            continue
        if not user_horizon(ledger, row):
            continue
        text = row["content"]
        source = {**row, "quote": text, "offset": 0}
        if (any(not _uncertain(text, m.start(), m.end(), "horizon", goal) for m in _FIRST.finditer(text)) or any(
                not blocked and f.unit in {"months", "years"} and not f.restricted
                and not _uncertain(text, f.start, f.end, "horizon", goal)
                for f, blocked in ledger.bindings(source))):
            choices.append(key)
    if choices:
        return dict(code="wrong_duration_source", path="horizon", candidate_sources=choices[:3],
                    message="horizon 请引用用户实际选择的计算期间。条款的阶段期限只用于 duration_ref。")
    return dict(code="duration_missing", path="horizon", message="需要用户明确选择计算期间，不能以条款期限代替。")


def _bind(ledger, ref, cite, role, plan, *, selected_horizons=None):
    """Only infer fields from one exact, active occurrence of the required kind."""
    goal = plan["goal"]
    first = _FIRST.search(cite["quote"])
    explicit = "value" in ref and "unit" in ref
    bindings = list(ledger.bindings(cite))
    options = [(f, blocked) for f, blocked in bindings if f.unit in _UNITS[role]]
    text = cite["quote"] if cite["kind"] == "image" else ledger.records[cite["id"]]["content"]
    if role == "horizon" and goal not in ("scenario", "remaining_due"):
        position = cite["offset"] + first.start() if first else options[0][0].start if options else cite["offset"]
        if _HYPOTHESIS.search(re.split(r"[。；;！？!?\n]", text[max(0, position - 100):position])[-1]):
            raise EvidenceError("scenario_required", "用户是在假设计费情景，请用 goal=scenario 并保留假设条件。")
    if role in ("stage", "horizon") and first and goal != "remaining_due":
        start = cite.get("offset", 0) + first.start()
        stop = start + len(first[0])
        if any(not start <= f.start < stop for f, _ in options):
            raise EvidenceError("ambiguous_input", "请分别引用首期和其他期间。")
        if role == "horizon" and _uncertain(text, start, stop, role, goal):
            raise PlanInputError([_duration_problem(ledger, goal, selected_horizons)])
        return False  # Keep 首月, 第1个月 etc. as semantic references.
    if role == "price" and not options and _FREE.search(cite["quote"]):
        return False
    if role != "horizon" and explicit and len(options) != 1:
        # The compiler verifies disambiguated explicit terms and rate-specific semantics.
        return False
    if not options:
        if role == "stage":
            raise EvidenceError("unit_mismatch", "duration_ref 必须引用条款期限。持续费率只填 price。")
        if role == "horizon" and goal != "remaining_due":
            raise PlanInputError([_duration_problem(ledger, goal, selected_horizons)])
        raise EvidenceError("unit_mismatch", "请引用完整数字和与字段相符的计价单位。")
    if len(options) != 1:
        raise EvidenceError("ambiguous_input", "请缩短引文，每项只引用一个对应数字和完整单位。")
    f, blocked = options[0]
    if blocked:
        raise EvidenceError(blocked, "请引用当前有效的数值并核对更正对象。")
    if (role == "horizon" and goal != "remaining_due" and (f.restricted or f.field == "initial_period")):
        raise PlanInputError([_duration_problem(ledger, goal, selected_horizons)])
    if _uncertain(text, f.start, f.end, role, goal):
        if role == "horizon" and goal != "remaining_due":
            raise PlanInputError([_duration_problem(ledger, goal, selected_horizons)])
        raise EvidenceError("ambiguous_input", "请排除否定、转述、备选和区间，引用已明确适用的数值。")
    if not explicit and not any(x.value == f.value and x.unit == f.unit for x in figures(cite["quote"])):
        raise EvidenceError("invalid_quote", "补全数值需要连续引用完整的数字和单位。")
    try:
        value = decimal_value(ref.get("value", format(f.value, "f")))
    except ValueError:
        raise EvidenceError("invalid_input", "请检查十进制数字精度与范围。") from None
    if f.unit != "money" and (value <= 0 or value != int(value)):
        raise EvidenceError("invalid_input", "整期和数量请使用正整数。")
    if ref.get("unit", f.unit) != f.unit:
        raise EvidenceError("unit_mismatch", "所填单位与原文不符，请核对计费单位。")
    if "currency" in ref and (f.unit != "money" or ref["currency"] != plan["currency"]):
        raise EvidenceError("currency_mismatch", "请核对该引用的币种，不同币种须分别核算。")
    if value != f.value:
        raise EvidenceError("amount_mismatch", "所填数值与引文数字不一致。")
    offset = ref.get("offset") if selected_horizons is not None else None
    ledger.current_input(cite, value, f.unit, plan["currency"], stage=role == "stage", selected_offset=offset)
    if explicit:
        return False
    ref.setdefault("value", format(value, "f"))
    ref.setdefault("unit", f.unit)
    return True


def _single_rate(ledger, charge, cite):
    if "stages" in charge or "event" in charge or "basis" not in charge:
        raise EvidenceError("invalid_input", "单一持续价只填 basis 和 price，分段价请用 stages。")
    text = cite["quote"] if cite["kind"] == "image" else ledger.records[cite["id"]]["content"]
    rates = [f for f, _ in ledger.bindings(cite) if f.unit == "money"]
    if len(rates) != 1:
        raise EvidenceError("invalid_stage", "请在 stages 中明确列出费率和使用期限。")
    rate = rates[0]
    prefix = re.split(r"[。；;！？\n，,]", text[max(0, rate.start - 90):rate.start])
    before = re.split(r"[。；;！？\n]", text[max(0, rate.start - 65):rate.start])[-1]
    after = re.split(r"[。；;！？\n]", text[rate.start:rate.end + 65])[0]
    # A limited rate can be introduced in the preceding clause/sentence. A
    # distinct activation fee or benefit with its own duration is not a rate.
    if (_bounded_rate(before, after, rate.field) or _LIMITED.search(prefix[-1])
            or (len(prefix) > 1 and _LIMITED.fullmatch(prefix[-2].strip())) or _FOLLOWING.search(text)):
        raise EvidenceError("invalid_stage", "限时价格必须在 stages 中引用 duration_ref。")
    charge["stages"] = [{"price": charge.pop("price")}]


def normalize_plan(ledger, args, *, selected_horizons=None):
    """Pure preflight for schema-validated tool inputs. Full plan validation still follows."""
    refs = args["refs"]
    if not 1 <= len(refs) <= 16 or not all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,29}", k) for k in refs):
        raise PlanInputError([dict(code="invalid_input", path="refs",
                                   message="请提供 1 至 16 个英文短名，字母开头，每个不超过 30 个字符。")])
    result = deepcopy(args)
    changes, issues = [], []
    cites = {}
    for key, role, path in _references(result):
        if len(issues) >= 4:
            break
        if key not in refs:
            issues.append(dict(code="missing_input", path=path,
                               message="此处引用名未在 refs 定义，请补充对应的原文或移除无依据的可选引用。"))
            continue
        ref = result["refs"][key]
        try:
            if key not in cites:
                cites[key] = ledger.citation(ref)
            cite = cites[key]
            if cite.get("prior_observation"):
                raise EvidenceError("superseded_input", "请勿使用已被后续观察替代的证据。")
            if (role == "horizon" and result["goal"] != "remaining_due"
                    and not user_horizon(ledger, cite, selected_horizons)):
                issues.append(_duration_problem(ledger, result["goal"], selected_horizons))
            elif role != "source" and _bind(ledger, ref, cite, role, result, selected_horizons=selected_horizons):
                changes.append(role)
        except PlanInputError as exc:
            issues.extend(exc.errors)
        except EvidenceError as exc:
            issues.append(dict(code=exc.code, path=path, message=str(exc)))
    for i, charge in enumerate(result["charges"]):
        if charge["kind"] != "recurring" or charge.get("price") not in cites:
            continue
        try:
            _single_rate(ledger, charge, cites[charge["price"]])
            changes.append("single_rate")
        except EvidenceError as exc:
            issues.append(dict(code=exc.code, path=f"charges[{i}]", message=str(exc)))
    if issues:
        raise PlanInputError(issues)
    return result, changes
