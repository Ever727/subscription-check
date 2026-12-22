"""Release V2.5 results from one frozen, permission-filtered batch.

Claims and plan descriptors come from the server. The independent reviewer can only
judge their IDs. Rebuilding display data from the release set avoids trusting its prose.
"""

from graphlib import CycleError, TopologicalSorter
import re

from .review_v25 import InvalidReview, ids, index, receive, require
from .tools import QUESTIONS


PROMPTS = {
    **QUESTIONS,
    "terms": "请补充与这个问题有关的条款，包含适用条件和例外。",
    "price": "请补充本套餐的单价、币种和计费周期。",
    "region": "请提供订阅所在地区适用的规则。",
    "channel": QUESTIONS["provider"],
    "activation": "这次是首次开通、续订，还是恢复以前的订阅？",
}


def _location(cite):
    return tuple(cite.get(k) for k in ("id", "source_id", "version", "turn_id", "page", "region", "offset", "quote"))


def _price_location(price, cite):
    # Price offsets point at the value, citation offsets at the start of its quote.
    start = cite.get("offset", 0)
    return (all(cite.get(k) == price.get(k) for k in ("id", "version", "turn", "region", "quote"))
            and start <= price["offset"] < start + len(cite["quote"]))


def adapt_plan(plan, *, targets, refs, first=1, scope_refs=()):
    """Bind a compiler result to claim IDs. Missing scope bindings remain empty for repair."""
    by_location = {_location(cite): key for key, cite in refs.items()}
    claims, lines = [], {}
    descriptor = {"id": plan["id"], "targets": list(targets), "items": []}
    for number, item in enumerate(plan["items"], first):
        trace = item["calculation"]
        billing = trace["billing"]
        require(trace["turn"] == plan["turn"] and trace["ledger_version"] == plan["version"])
        require(billing["plan_id"] == plan["id"] and billing["line_id"] == trace["id"])
        key = f"C{number}"
        bound = [by_location.get(_location(cite)) for cite in item["evidence"]]
        require(bound and None not in bound)
        role = billing["role"]
        if role == "line":
            price = billing["price_ref"]
            matches = [k for k in bound if _price_location(price, refs[k])]
            require(len(matches) == 1 and trace["id"] not in lines)
            lines[trace["id"]] = key
            descriptor["items"].append({"line": key, "ref": matches[0], "scope_refs": list(scope_refs)})
            depends_on = []
        else:
            require(role in {"total", "subtotal"} and role not in descriptor)
            require(lines and set(billing["depends_on"]) == lines.keys())
            require(len(lines) == len(billing["depends_on"]))
            descriptor[role] = key
            depends_on = [lines[k] for k in billing["depends_on"]]
        claims.append({"id": key, "text": item["text"], "targets": list(targets),
                       "refs": bound, "calculation": trace, "depends_on": depends_on})
    return claims, descriptor


def _dependencies(questions, claims, gaps, plans, refs):
    """The compiler's line dependencies cannot be removed by a submitted draft."""
    require(questions and (claims or gaps))
    for prefix, rows in (("Q", questions), ("C", claims), ("G", gaps), ("P", plans), ("R", refs)):
        require(all(isinstance(key, str) and re.fullmatch(prefix + r"[1-9][0-9]*", key) for key in rows))
    for cite in refs.values():
        require(isinstance(cite.get("quote"), str) and cite["quote"].strip()
                and isinstance(cite.get("id"), str))
    for row in (*claims.values(), *gaps.values(), *plans.values()):
        ids(row.get("targets"), questions)
    for row in gaps.values():
        require(isinstance(row.get("field"), str) and row["field"] in PROMPTS)
    graph = {}
    for key, row in claims.items():
        require(isinstance(row.get("text"), str) and row["text"].strip())
        ids(row.get("refs"), refs)
        graph[key] = set(ids(row.get("depends_on", []), claims, empty=True))

    bound = set()
    for pid, plan in plans.items():
        lines = index(plan["items"], "line", known=claims)
        require(lines)
        for line, item in lines.items():
            require(item["ref"] in claims[line]["refs"])
            ids(item["scope_refs"], refs, empty=True)
        roles = [("line", k) for k in lines]
        roles.extend((r, plan[r]) for r in ("total", "subtotal") if r in plan)
        for role, key in roles:
            require(key in claims and key not in bound)
            bound.add(key)
            require(set(claims[key]["targets"]) == set(plan["targets"]))
            detail = claims[key].get("calculation", {}).get("billing")
            if detail:
                require(detail["plan_id"] == pid and detail["role"] == role)
            if role != "line":
                graph[key].update(lines)
    require(all(k in bound or "calculation" not in c for k, c in claims.items()))
    try:
        return graph, list(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise InvalidReview("候选依赖出现循环。") from exc


def _issue(code, targets, affected, sources=(), action="repair"):
    return {"code": code, "targets": targets, "affected": affected, "sources": list(sources), "next": action}


def _fee_problem(plan, check, claims):
    """Compare actual row IDs, tariff locations and scope, never counts or filenames."""
    if not check or check["unresolved"] or check["excluded"]:
        return "missing_binding", []
    actual = {}
    for row in check["items"]:
        if row["line"] is None:
            return "missing_charge", [row["ref"]]
        actual[row["line"]] = row
    if set(actual) != {item["line"] for item in plan["items"]}:
        return "missing_charge", []
    for item in plan["items"]:
        selected = actual[item["line"]]
        if not item["scope_refs"] or not selected["scope_refs"]:
            return "missing_binding", []
        if (item["ref"] != selected["ref"] or set(item["scope_refs"]) != set(selected["scope_refs"])
                or not set(item["scope_refs"]) <= set(claims[plan["total"]]["refs"])):
            return "wrong_applicability", selected["scope_refs"]
    return None


def _missing_scope(plan, check, issues):
    """An empty scope slot is repairable only if the reviewer found no other fee problem."""
    pid, targets = plan["id"], plan["targets"]
    if check is not None:
        rows = check["items"]
        missing = [row["ref"] for row in rows if row["line"] is None]
        if missing:
            issues.append(_issue("missing_charge", targets, [pid], missing, "recalculate"))
            return
        expected = {r["line"]: r["ref"] for r in plan["items"]}
        if {r["line"]: r["ref"] for r in rows} != expected:
            issues.append(_issue("wrong_applicability", targets, [pid], action="recalculate"))
            return
        if check["excluded"] or check["unresolved"] or any(row["scope_refs"] for row in rows):
            issues.append(_issue("missing_binding", targets, [pid], action="stop"))
            return
    # Keep explicit source restrictions and the reviewer's choice to stop.
    if not any(i["code"] == "missing_binding" and {pid, plan["subtotal"]}.intersection(i["affected"])
               for i in issues):
        issues.append(_issue("missing_binding", targets, [pid]))


def _verdict(claim, decision, issues):
    key = claim["id"]
    verdict = decision.get("verdict")
    condition = decision.get("condition", "").strip()
    billing = claim.get("calculation", {}).get("billing", {})
    if verdict == "SUPPORTED" and not billing.get("condition"):
        return verdict
    if verdict == "CONDITIONAL" and condition and condition in claim["text"]:
        return verdict
    if not any(key in i["affected"] for i in issues):
        code = "review_invalid" if not verdict else "missing_binding"
        issues.append(_issue(code, claim["targets"], [key]))
    return None


def _release(claims, gaps, refs, plans, graph, order, decisions, coverage, checks, issues):
    approved = {}
    by = {key for key, item in {**claims, **gaps}.items()
          if all(key in coverage.get(q, {}).get("by", []) for q in item["targets"])}
    for key, row in claims.items():
        if key not in by and not any(key in issue["affected"] for issue in issues):
            issues.append(_issue("missing_answer", row["targets"], [key]))
    prompts = []
    for key, row in gaps.items():
        if key in by and decisions.get(key, {}).get("verdict") == "SUPPORTED":
            prompts.append({"id": key, "targets": row["targets"], "field": row["field"],
                            "text": PROMPTS[row["field"]]})
    for pid, plan in plans.items():
        if "total" not in plan:
            # Keep the approved subtotal. Its absent scope binding is a repair
            # opportunity, never permission to present it as a complete total.
            if "subtotal" in plan and not all(i["scope_refs"] for i in plan["items"]):
                _missing_scope(plan, checks.get(pid), issues)
            continue
        problem = _fee_problem(plan, checks.get(pid), claims)
        if problem:
            code, sources = problem
            issues.append(_issue(code, plan["targets"], [plan["total"]], sources))

    # Freeze scope restrictions before traversing dependencies. A verdict on a
    # different candidate must not veto a total based on list ordering.
    blocked = {k for issue in issues if issue["code"] != "unmapped_goal" for k in issue["affected"]}
    pending = {q for row in issues + prompts for q in row["targets"]}
    summaries = {plan["total"]: plan for plan in plans.values() if "total" in plan}
    for key in order:
        claim = claims[key]
        verdict = _verdict(claim, decisions.get(key, {}), issues)
        if not verdict or key not in by:
            continue
        if key in blocked:
            continue
        if key in summaries and pending.intersection(summaries[key]["targets"]):
            continue
        if any(k not in approved or (approved[k]["verdict"] == "CONDITIONAL" and verdict != "CONDITIONAL")
               for k in graph[key]):
            issues.append(_issue("missing_binding", claim["targets"], [key]))
            continue
        approved[key] = {**claim, "verdict": verdict, "evidence": [refs[r] for r in claim["refs"]]}

    alternate = {plan["subtotal"] for key, plan in summaries.items()
                 if key in approved and plan.get("subtotal") in approved}
    return [approved[key] for key in claims if key in approved and key not in alternate], prompts, alternate


def _outcome(qid, coverage, issues, approved, prompts, alternate):
    row = coverage.get(qid, {})
    linked = [k for k in row.get("by", []) if k not in alternate]
    claims = [c for c in approved if c["id"] in linked]
    gaps = [g for g in prompts if g["id"] in linked]
    by = [c["id"] for c in claims + gaps]
    codes = {i["code"] for i in issues if qid in i["targets"]}
    if claims:
        if codes or gaps or row["state"] not in {"answered", "conditional"} or len(linked) != len(by):
            return "partial", by
        if row["state"] == "conditional" or any(c["verdict"] == "CONDITIONAL" for c in claims):
            return "conditional", by
        return "answered", by
    if "conflict" in codes:
        return "conflict", by
    if gaps:
        return "waiting", by
    if not row or codes.intersection({"review_invalid", "transport_error", "budget_stop"}):
        return "unverified", by
    return "open" if row["state"] == "open" else "unverified", by


def publish(*, questions, claims, gaps, refs, review, plans=(), user_sources=None, source_ids=()):
    """Use only effective, authorized, already localized sources for this revision."""
    initial = {}
    try:
        initial = index(questions)
        active = dict(initial)
        sentences, needs, fees = index(claims), index(gaps), index(plans)
        graph, order = _dependencies(active, sentences, needs, fees, refs)
        decisions, coverage, checks, issues = receive(
            review, active, {**sentences, **needs}, fees, refs, user_sources or {}, source_ids)
        approved, prompts, alternate = _release(sentences, needs, refs, fees, graph, order, decisions,
                                                coverage, checks, issues)
        for qid in active:
            if not coverage.get(qid, {}).get("by") and not any(qid in i["targets"] for i in issues):
                issues.append(_issue("missing_answer", [qid], [qid]))
        complete = (len(approved) + len(prompts) + len(alternate) == len(sentences) + len(needs)
                    and len(coverage) == len(active)
                    and not any(i["code"] in {"missing_answer", "unmapped_goal"} for i in issues))
        review_status = "complete" if complete else "incomplete"
    except InvalidReview:
        active = initial
        coverage, approved, prompts, alternate = {}, [], [], set()
        issues = [_issue("review_invalid", list(active), [], action="stop")]
        complete, review_status = False, "invalid"

    results = []
    for qid, question in active.items():
        state, by = _outcome(qid, coverage, issues, approved, prompts, alternate)
        results.append({**question, "state": state, "by": by})
    for n, item in enumerate(issues, 1):
        item["id"] = f"I{n}"
    done = results and all(q["state"] == "answered" for q in results)
    status = "complete" if done else "partial" if approved else "needs_input" if prompts else "unverified"
    return {"answer": "\n\n".join(item["text"] for item in approved + prompts),
            "claims": approved, "gaps": [g["text"] for g in prompts], "gap_items": prompts,
            "questions": results, "issues": issues, "review_complete": complete,
            "review_status": review_status, "status": status}
