"""A single constrained R2 correction and its independent second receipt."""

from copy import deepcopy

from .evidence import string
from .publication import PROMPTS
from .release_r2 import _result
from .review_v25 import index, require


class _Permit(dict):
    """Only dict entries are model-visible. Keep the immutable base off the wire."""

    def __init__(self, frozen, first, fields):
        super().__init__(fields)
        self.base = deepcopy(frozen)
        self.original = deepcopy(first)
        self.fields = deepcopy(fields)
        self.used = False
        self.edit = None


def _binding(frozen, first, issue):
    """Do not fill a coverage slot when an actual fee or its applicability is in doubt."""
    plans = [plan for plan in frozen["plans"] if plan["targets"] == issue["targets"]]
    if len(plans) != 1 or not issue["sources"]:
        return None
    plan, = plans
    missing = [r["line"] for r in plan["items"] if not r["scope_refs"]]
    if ("subtotal" not in plan or "total" in plan or len(missing) != 1
            or not {plan["id"], plan["subtotal"]}.intersection(issue["affected"])):
        return None
    if any(i["code"] in {"missing_charge", "wrong_applicability", "wrong_period", "conflict"}
           and set(i["targets"]) & set(plan["targets"]) for i in first["issues"]):
        return None
    # R3 records missing inputs in the plan even when no question was drafted.
    missing_inputs = plan.get("gaps", (g["field"] for g in frozen["gaps"] if g["targets"] == plan["targets"]))
    if {"price", "quantity", "activation", "duration"}.intersection(missing_inputs):
        return None
    if not {r["line"] for r in plan["items"]} <= set(index(first["claims"])):
        return None
    return dict(plan_id=plan["id"], line=missing[0], allowed=["bind", "decline"])


def offer(frozen, first, *, edit_gaps=False):
    """Offer one fixable defect, preserving all approved siblings even in the same question."""
    if first.get("review_status") == "invalid":
        return None
    claims = index(frozen["claims"])
    gaps = index(frozen["gaps"]) if edit_gaps else {}
    approved = index(first["claims"] + first["gap_items"])
    options = []
    for issue in first["issues"]:
        if (issue["next"] != "repair" or len(issue["targets"]) != 1
                or issue["code"] not in {"missing_answer", "unmapped_goal", "missing_binding",
                                         "wrong_period", "wrong_applicability", "invalid_argument"}):
            continue
        target, = issue["targets"]
        item = dict(issue_id=issue["id"], base_revision=1, code=issue["code"], targets=[target],
                    affected=issue["affected"], sources=issue["sources"])
        if issue.get("path"):
            item["path"] = issue["path"]
        if issue["code"] == "unmapped_goal":
            item["anchors"] = index(first["questions"])[target]["anchors"]
        affected = set(issue["affected"])
        binding = _binding(frozen, first, issue) if issue["code"] == "missing_binding" else None
        if binding:
            options.append((0, {**item, **binding}))
            continue
        if affected & approved.keys():
            continue
        gap = gaps.get(issue["affected"][0]) if len(issue["affected"]) == 1 else None
        if gap and issue["code"] == "wrong_applicability":
            if gap["targets"] == [target]:
                item.update(gap_id=gap["id"], field=gap["field"], allowed=["gap", "decline"])
                options.append((1, item))
            continue
        old = None
        if len(affected) == 1 and affected <= claims.keys():
            old = claims[next(iter(affected))]
            if old["targets"] != [target] or old.get("calculation"):
                continue
            item["claim_id"] = old["id"]
            if not item["sources"]:
                item["sources"] = old["refs"]
        elif issue["code"] != "unmapped_goal" and affected - {target}:
            continue
        uses = [c["calculation"]["id"] for c in first["claims"]
                if c.get("calculation") and c["targets"] == [target]]
        if not (item["sources"] or uses):
            continue
        if uses and (not old or old.get("depends_on")):
            item["uses"] = uses
        item["allowed"] = ["revise", "decline"] if old else ["revise", "gap", "decline"]
        priority = 1 if old and old.get("depends_on") else 2 if old else 3
        options.append((priority, item))
    return _Permit(frozen, first, deepcopy(min(options, key=lambda pair: pair[0])[1])) if options else None


def _reference(ledger, permit, ref):
    if isinstance(ref, str):
        ref = {"id": ref}
    require(isinstance(ref, dict) and isinstance(ref.get("id"), str))
    key = ref["id"]
    if key in permit.base["refs"]:
        require(set(ref) == {"id"} and ledger.refs.get(key) == permit.base["refs"][key])
        cite = ledger.citation(key)
    else:
        require({"id", "quote"} <= ref.keys() <= {"id", "quote", "offset", "region"})
        cite = ledger.citation(ref)
    allowed = permit["sources"]
    require(cite["id"] in allowed or any(cite == permit.base["refs"].get(k) for k in allowed))
    record = ledger.records[cite["id"]]
    if record["kind"] != "image" and "read_ranges" in record:
        pos = cite["offset"]
        require(any(start <= pos and pos + len(cite["quote"]) <= end for start, end in record["read_ranges"]))
    return ledger.bind(cite)


def _revise(batch, permit, value, ledger):
    require(isinstance(value, dict) and value.keys() <= {"text", "refs", "uses"})
    text = string(value, "text", 650)
    refs, uses = value.get("refs", []), value.get("uses", [])
    require(isinstance(refs, list) and len(refs) <= 10 and isinstance(uses, list)
            and all(isinstance(k, str) and k in permit.get("uses", []) for k in uses)
            and len(uses) == len(set(uses)) and bool(refs or uses))
    approved = index(permit.original["claims"])
    keys = [_reference(ledger, permit, ref) for ref in refs]
    dependencies = [k for k, c in approved.items() if c.get("calculation", {}).get("id") in uses]
    for k in dependencies:
        keys.extend(approved[k]["refs"])
    keys = list(dict.fromkeys(keys))
    require(keys)
    existing = index(batch["claims"])
    old = existing.get(permit.get("claim_id"))
    if permit.get("uses") or old and old.get("depends_on"):
        # A rewritten explanation must still derive from the approved plan.
        require(bool(uses))
    require(not any(c["text"] == text and set(c["refs"]) == set(keys)
                    and set(c.get("depends_on", [])) == set(dependencies) for c in existing.values()))
    slot = old["id"] if old else "C" + str(max((int(k[1:]) for k in existing), default=0) + 1)
    proposal = dict(id=slot, targets=permit["targets"], refs=keys, text=text, depends_on=dependencies)
    if old:
        batch["claims"][batch["claims"].index(old)] = proposal
    else:
        batch["claims"].append(proposal)
    return slot


def _check_rebuild(before, after, permit, ref):
    """Only plan IDs and the proposed scope may change. Do not let repair re-price the order."""
    prior = index(before["plans"])[permit["plan_id"]]
    related = [p for p in after["plans"] if p["targets"] == permit["targets"]]
    require(len(related) == 1)
    plan, = related
    require(plan["id"] != prior["id"] and plan.get("total") == prior["subtotal"])
    rows = deepcopy(prior["items"])
    for row in rows:
        if row["line"] == permit["line"]:
            row["scope_refs"] = [ref]
    require(plan["items"] == rows)
    require(before["questions"] == after["questions"] and before["gaps"] == after["gaps"])
    changed = index(after["claims"])
    require(index(before["claims"]).keys() == changed.keys())
    for claim in before["claims"]:
        new = changed[claim["id"]]
        old_trace = claim.get("calculation")
        if not old_trace or old_trace["billing"]["plan_id"] != prior["id"]:
            require(claim == new)
            continue
        trace = new["calculation"]
        require(trace["billing"]["plan_id"] == plan["id"] and old_trace["id"].replace(
            prior["id"] + ".", plan["id"] + ".", 1) == trace["id"] == trace["billing"]["line_id"])
        require(new["targets"] == claim["targets"] and new["depends_on"] == claim["depends_on"])
        require(all(trace.get(k) == old_trace.get(k) for k in
                    ("value", "currency", "display_unit", "turn", "ledger_version", "expression", "assumptions")))
        immutable = ("start", "end", "cycles", "units", "period", "price_ref", "condition", "factors", "derivation")
        require(all(trace["billing"].get(k) == old_trace["billing"].get(k) for k in immutable))
        if old_trace["billing"]["role"] == "line":
            require(new["text"] == claim["text"] and new["refs"] == claim["refs"])
            inputs = deepcopy(old_trace["inputs"])
            if "cycles" in inputs:
                inputs["cycles"]["id"] = plan["id"]
            require(trace["inputs"] == inputs)
    return plan["total"]


def apply(frozen, permit, response, ledger, *, rebuild=None):
    """Consume this permit, constructing a detached revision. The caller checks session liveness."""
    require(isinstance(permit, _Permit) and not permit.used)
    permit.used = True
    require(permit == permit.fields and permit.base == frozen and isinstance(response, dict))
    action = response.get("action")
    require(action in permit["allowed"] and response.get("issue_id") == permit["issue_id"]
            and type(response.get("base_revision")) is int and response["base_revision"] == permit["base_revision"])
    extra = {"revise": {"claim"}, "gap": {"gap"}, "bind": {"ref"}, "decline": set()}
    require(set(response) == {"action", "issue_id", "base_revision"} | extra[action])
    if action == "decline":
        return None
    batch = deepcopy(frozen)
    for row in permit.original["questions"]:
        if row["id"] not in index(batch["questions"]):
            batch["questions"].append({k: row[k] for k in ("id", "intent", "anchors")})
    require(all(ledger.refs.get(k) == r for k, r in frozen["refs"].items()))
    if action == "bind":
        require(callable(rebuild))
        ref = _reference(ledger, permit, response["ref"])
        before = deepcopy(batch)
        batch = rebuild(batch, permit, ref)
        slot = _check_rebuild(before, batch, permit, ref)
    elif action == "revise":
        slot = _revise(batch, permit, response["claim"], ledger)
    else:
        gap = response["gap"]
        require(isinstance(gap, dict) and set(gap) == {"field", "text"}
                and isinstance(gap["field"], str) and gap["field"] in PROMPTS)
        if "gap_id" in permit:
            slot = permit["gap_id"]
            old = index(batch["gaps"])[slot]
            text = string(gap, "text", 500)
            require(gap["field"] == old["field"] and old["targets"] == permit["targets"] and text != old["text"])
            old["text"] = text
        else:
            require(not any(g["field"] == gap["field"] and g["targets"] == permit["targets"] for g in batch["gaps"]))
            slot = "G" + str(max((int(g["id"][1:]) for g in batch["gaps"]), default=0) + 1)
            batch["gaps"].append(dict(id=slot, targets=permit["targets"], field=gap["field"],
                                      text=string(gap, "text", 650)))
    batch["refs"] = deepcopy(ledger.refs)
    permit.edit = (action, slot, deepcopy(batch))
    return batch


def _counterevidence(first, second):
    """A fresh, anchored contradiction must never be resurrected by rollback."""
    approved = index(first["claims"])
    withdrawn, issues = set(), []
    for issue in second["issues"]:
        if issue["code"] not in ("conflict", "missing_charge", "wrong_applicability") or not issue["sources"]:
            continue
        affected = approved.keys() & set(issue["affected"])
        if issue["code"] == "missing_charge":
            affected |= {k for k, row in approved.items() if row["targets"] == issue["targets"]
                         and row.get("calculation", {}).get("billing", {}).get("role") == "total"}
        if affected:
            withdrawn.update(affected)
            issues.append(issue)
    if not withdrawn:
        return first
    while True:
        consumers = {k for k, row in approved.items() if set(row.get("depends_on", [])) & withdrawn}
        if consumers <= withdrawn:
            break
        withdrawn.update(consumers)
    goals = {q["id"]: {"status": "complete" if q["state"] in ("answered", "conditional") else "partial"}
             for q in first["questions"]}
    return _result(index(first["questions"]), goals,
                   [v for k, v in approved.items() if k not in withdrawn], first["gap_items"],
                   first["issues"] + issues, "incomplete")


def merge(first, second, permit):
    """Keep revision one on a failed repair; reject changes outside the one approved slot."""
    if (not isinstance(permit, _Permit) or permit.original != first or permit.fields != permit or not permit.edit
            or second.get("review_status") == "invalid"):
        return first
    action, slot, batch = permit.edit
    fallback = _counterevidence(first, second)
    if fallback is not first:
        return fallback
    prior = index(first["claims"] + first["gap_items"])
    visible = index(second["claims"] + second["gap_items"])
    candidates = index(batch["claims"] + batch["gaps"])
    if slot not in visible or visible.keys() - prior.keys() - {slot}:
        return first
    for key, row in prior.items():
        if action == "bind" and row.get("calculation", {}).get("billing", {}).get("plan_id") == permit["plan_id"]:
            if key not in visible or row["verdict"] != visible[key]["verdict"]:
                return first
        elif visible.get(key) != row:
            return first
    for key, row in visible.items():
        if any(row.get(field) != candidates[key].get(field) for field in ("text", "targets", "calculation", "field")):
            return first
        if key.startswith("C") and (row["refs"] != candidates[key]["refs"] or
                                     row["evidence"] != [batch["refs"][r] for r in row["refs"]]):
            return first
    if index(first["questions"]).keys() != index(second["questions"]).keys():
        return first
    for q in second["questions"]:
        if q["id"] not in permit["targets"] and q != index(first["questions"])[q["id"]]:
            return first
    # A reviewer cannot silently drop another unresolved issue to mark a
    # different goal as complete. Issue IDs are local to each receipt.
    def signature(issue):
        return issue["code"], frozenset(issue["targets"]), frozenset(issue["affected"])

    remaining = {signature(i) for i in first["issues"] if i["id"] != permit["issue_id"]}
    if not remaining <= {signature(i) for i in second["issues"]}:
        return first
    return second
