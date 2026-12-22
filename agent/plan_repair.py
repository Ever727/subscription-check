"""D2: bind one missing scope citation and recompile a detached plan for review."""
from copy import deepcopy
import re

from .billing import _EXCLUSIVE
from .evidence import EvidenceError, figures
from .task_evidence import location


def _context(tools):
    task = tools.task.task
    return task["task_id"], task["task_revision"], tuple(tools.task.plan_targets)


class PlanSnapshot:
    """Keep the successful call, not mutable draft data supplied by the repairer."""
    def __init__(self, tools, args):
        self._args = deepcopy(args)
        self._plan = deepcopy(tools.plan)
        self._context = _context(tools)

    def arguments(self):
        return deepcopy(self._args)

    def current(self, tools):
        if (self._context != _context(tools) or self._plan != tools.plan
                or tools.plan_attempts != 1 or tools.rejected_plan_id == "P1"
                or tools.ledger.version != self._plan["version"] or tools.ledger.turn != self._plan["turn"]):
            return False
        # All P1 evidence must still be bound and resolve to the same page,
        # version and surroundings. Merely extending read_ranges is harmless.
        for item in self._plan["items"]:
            for cite in item["evidence"]:
                if ("source_id" not in cite or cite not in tools.ledger.refs.values()
                        or tools.ledger.resolve(location(cite)) != cite
                        or cite.get("prior_observation") or cite.get("truncated")):
                    return False
        return True


def _adjacent_scope(record, price):
    """Only offer a standalone declaration immediately after the sole price.

    The old compiler's document hint alone can span multiple products. D2
    deliberately skips long pages, intervening headings, conditions and lists.
    The independent reviewer still decides applicability to the user's goal.
    """
    text = record["content"]
    if record["kind"] not in ("text", "web") or len(text) > 600 or "█" in text:
        return None
    matches = list(_EXCLUSIVE.finditer(text))
    rates = [f for f in figures(text) if f.unit in ("money", "months", "years", "periods")]
    if (len(matches) != 1 or len(rates) != 1 or rates[0].unit != "money"
            or rates[0].start != price["offset"]):
        return None
    rate, scope = rates[0], matches[0]
    before = text[:rate.start].strip()
    between = text[rate.end:scope.start()]
    after = text[scope.end():]
    if (len(before) > 100 or re.search(r"[，,。；;！？?!\n]|首月|首年|阶段|试用|之后|另收|仅限|除外", before)
            or before.count("套餐") > 1
            or not re.fullmatch(r"\s*(?:" + re.escape(price["source_currency"]) + r")?\s*[，,。；;]\s*", between)
            or not re.fullmatch(r"\s*[。；;！!]?\s*", after)):
        return None
    return {"id": record["id"], "quote": scope[0], "offset": scope.start()}


def _eligible(tools):
    snapshot, plan = tools.plan_snapshot, tools.plan
    if (not snapshot or not snapshot.current(tools) or plan["id"] != "P1" or tools.scope_refs
            or plan["gaps"] or plan.get("missing_ranges") or len(plan["items"]) != 2
            or len(tools.task.plan_targets) != 1
            or any(w["target"] in tools.task.plan_targets for w in tools.task.withdrawals)):
        return None
    args = snapshot.arguments()
    if args.get("coverage_refs") or len(args["charges"]) != 1 or len(args["refs"]) >= 16:
        return None
    charge = args["charges"][0]
    stages = charge.get("stages", [{"price": charge.get("price")}])
    if charge["kind"] != "recurring" or len(stages) != 1 or stages[0].get("duration_ref"):
        return None
    line, summary = (item["calculation"]["billing"] for item in plan["items"])
    if line["role"] != "line" or summary["role"] != "subtotal" or line["price_key"] != stages[0]["price"]:
        return None
    price = line["price_ref"]
    if plan["summary"].get("check_coverage") != [price["id"]]:
        return None
    record = tools.ledger.records[price["id"]]
    ref = _adjacent_scope(record, price)
    return tools.ledger.citation(ref) if ref else None


def coverage_candidates(tools, sources=()):
    """Register an eligible R alias, optionally narrowed by reviewer E/R IDs."""
    try:
        cite = _eligible(tools)
    except EvidenceError:
        return []
    if not cite:
        return []
    ledger = tools.ledger
    if sources and cite["id"] not in sources and not any(ledger.refs.get(k) == cite for k in sources):
        return []
    key = ledger.bind(cite)
    if ledger.refs[key] != cite:
        return []
    return [{"ref": key, "source": cite["id"], "quote": cite["quote"], "section": cite["context"]}]


def _same_calculations(original, rebuilt, cite):
    """Compare complete compiler traces modulo the allowed P/K and scope changes."""
    if (rebuilt["id"] != "P2" or rebuilt["version"] != original["version"]
            or rebuilt["turn"] != original["turn"] or rebuilt["gaps"] or rebuilt.get("missing_ranges")):
        return False
    expected = deepcopy(original["items"])
    for number, item in enumerate(expected, 1):
        row = item["calculation"]
        row["id"] = f"P2.K{number}"
        row["billing"].update(plan_id="P2", line_id=row["id"])
    line, summary = expected
    line["calculation"]["inputs"]["cycles"]["id"] = "P2"
    total = summary["calculation"]
    total["inputs"]["line1"]["id"] = "P2.K1"
    total["billing"].update(role="total", label="合计", depends_on=["P2.K1"])
    summary["text"] = summary["text"].replace("已知项目小计", "合计", 1)
    if cite not in summary["evidence"]:
        summary["evidence"].append(cite)
    return rebuilt["items"] == expected


def rebuild_coverage(tools, ref):
    """Accept only a bound R key. The caller handles the permit and fresh review."""
    cite = _eligible(tools)
    if not cite or not isinstance(ref, str) or tools.ledger.refs.get(ref) != cite:
        raise EvidenceError("stale_reference", "范围引文不再适用于原方案。")
    args = tools.plan_args
    key = next(f"scope{i}" for i in range(1, 17) if f"scope{i}" not in args["refs"])
    args["refs"][key] = {"id": cite["id"], "quote": cite["quote"]}
    args["coverage_refs"] = [key]
    rebuilt = tools._build_plan(args)
    if not _same_calculations(tools.plan, rebuilt, cite):
        raise EvidenceError("invalid_revision", "补引不得改变原明细、口径或计算依赖。")
    return rebuilt


def previous_records(tools, approved):
    """Only the old numeric trace and reference IDs, never a second display candidate."""
    rows = []
    published = [c["calculation"] for c in approved if "calculation" in c]
    for item, current in zip(tools.plan["items"], published, strict=True):
        trace = item["calculation"]
        billing = trace["billing"]
        rows.append({"id": trace["id"], "replaced_by": current["id"], "role": billing["role"],
                     "value": trace["value"], "currency": trace["currency"], "expression": trace["expression"],
                     "inputs": {key: {k: v[k] for k in ("id", "unit", "value") if k in v}
                                for key, v in trace["inputs"].items()},
                     "depends_on": billing["depends_on"],
                     "refs": [tools.ledger.bind(cite) for cite in item["evidence"]]})
    return {"id": tools.plan["id"], "revision": 1, "rows": rows}
