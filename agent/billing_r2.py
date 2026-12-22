"""R2 billing candidates. The model selects evidence; the compiler checks units and arithmetic.

The presence of a scope citation makes a total eligible for independent review.
It never proves that the selected wording applies or that all fees were included.
"""

from .billing import _Plan, _require
from .plan_inputs import normalize_plan


class _ReviewPlan(_Plan):
    # No guessing account events or eligibility from keywords. A once-only
    # charge needs its own event citation, which the reviewer sees on the line.
    infer_policy = False
    once_period = "本次"
    once_label = "费用"

    def __init__(self, ledger, args, plan_id, selected_horizons):
        super().__init__(ledger, args, plan_id, selected_horizons=selected_horizons)
        self.line_scopes = {}
        for i, charge in enumerate(args["charges"]):
            stages = charge.get("stages", [charge])
            path = f"charges[{i}]"
            _require(len(stages) <= 1 or not charge.get("scope_refs"),
                     "ambiguous_reference", path + ".scope_refs", "请为每段价格分别指定范围引文。")
            for j, stage in enumerate(stages):
                location = path + (f".stages[{j}]" if "stages" in charge else "")
                _require("price" in stage, "missing_field", location + ".price", "请为每个收费项指明价格引文。")
                price = stage["price"]
                _require(price not in self.line_scopes, "duplicate_charge", location + ".price",
                         "同一价格出处不能重复计入。")
                _require(stage is charge or not (charge.get("scope_refs") and stage.get("scope_refs")),
                         "ambiguous_reference", location + ".scope_refs", "同一行只指定一次范围引文。")
                self.line_scopes[price] = stage.get("scope_refs") or charge.get("scope_refs", [])
        if self.scope:
            # A flat legacy list is unambiguous only for a single price.
            _require(len(self.line_scopes) == 1 and not any(self.line_scopes.values()),
                     "ambiguous_reference", "coverage_refs", "请将范围引文绑定到对应收费项或阶段。")
            self.line_scopes[next(iter(self.line_scopes))] = self.scope
            self.scope = []

    def _coverage_candidates(self, rows):
        # Only the model may choose scope references, including during repair.
        return ()

    def _check_coverage(self, rows):
        self.complete = True
        for row in rows:
            detail = row["billing"]
            cites = self._evidence(self.line_scopes[detail["price_key"]])
            for cite in cites:
                _require(cite["kind"] != "user", "wrong_applicability", "scope_refs",
                         "请引用描述该收费项目范围的材料。用户选择不证明收费范围。")
            detail["scope_cites"] = cites
            # Keep scope off the unit-price evidence. An incomplete scope
            # prevents a total without invalidating an independently valid line.
            self.extra_evidence.extend(cites)
            if not cites or any(cite.get("truncated") for cite in cites):
                self.complete = False


def build_r2(ledger, args, plan_id):
    """Compile schema-checked named references, without changing the ledger or inputs."""
    selected = frozenset(getattr(ledger, "r2_horizons", ()))
    normalized, changes = normalize_plan(ledger, args, selected_horizons=selected)
    plan = _ReviewPlan(ledger, normalized, plan_id, selected)
    for index, charge in enumerate(normalized["charges"]):
        plan.charge(charge, index)
    result = plan.finish()
    summary = result["summary"]
    summary["currency"] = plan.currency
    for row, item in zip(summary["rows"], result["items"]):
        trace = item["calculation"]
        detail = trace["billing"]
        row["amount"] = trace["value"]
        if detail["role"] == "line":
            row.update(start=detail["start"], end=detail["end"], cycles=detail["cycles"],
                       unit=plan.unit if detail["start"] is not None else "once",
                       scope_bound=bool(detail["scope_cites"]))
    if changes:
        summary["normalized"] = changes
    summary["next"] = "review" if args.get("output") == "fees_only" else "submit_answer"
    return result
