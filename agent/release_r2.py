"""R2 receipt and publication. Only the service owns question/candidate edges."""

from collections.abc import Mapping
from copy import deepcopy

from .publication import _dependencies, _fee_problem, _issue, _outcome, _verdict
from .review_v25 import InvalidReview, ids, index, receive, require


_GOALS = {"complete": "answered", "partial": "partial", "waiting": "waiting", "open": "open"}


def _inline_source(loc, records, refs):
    """An omitted charge may have no R alias yet. Validate the excerpt in the authorized view."""
    if isinstance(loc, str):
        return loc
    require(isinstance(loc, dict) and set(loc) <= {"id", "quote", "offset", "region"})
    key = loc.get("id")
    require(isinstance(key, str))
    if set(loc) == {"id"}:
        return key
    quote = loc.get("quote")
    require(isinstance(quote, str) and 0 < len(quote) <= 600 and quote.strip() and "█" not in quote)
    resolved = [k for k, cite in refs.items() if all(cite.get(a) == b for a, b in loc.items())]
    if not isinstance(records, Mapping) or key not in records:
        require(len(resolved) == 1)
        return resolved[0]
    record = records[key]
    if record["kind"] == "image":
        require(isinstance(loc.get("region"), str) and loc["region"].strip() and "offset" not in loc)
    else:
        text = record["content"]
        start = loc.get("offset", text.find(quote))
        require("region" not in loc and type(start) is int and start >= 0 and text.startswith(quote, start))
        require("offset" in loc or text.find(quote, start + 1) < 0)
        if "read_ranges" in record:
            require(any(a <= start and start + len(quote) <= b for a, b in record["read_ranges"]))
    # An issue can block a total but cannot create a fresh approved reference.
    return resolved[0] if len(resolved) == 1 else key


def _receipt(review, questions, candidates, plans, refs, user_sources, source_ids, *, model_review):
    """Reuse the strict ID, conflict and anchor checks; no reverse edges come from the model."""
    require(isinstance(review, dict) and {"decisions", "issues"} <= review.keys()
            <= {"decisions", "goals", "issues", "fee_checks"})
    packet = deepcopy(review)
    goals = None
    if not model_review:
        goals = index(packet.pop("goals"), known=questions)
        for row in goals.values():
            require(set(row) == {"id", "status"} and row["status"] in _GOALS)
    owners = {qid: [qid] for qid in questions}
    for row in (*candidates.values(), *plans.values()):
        owners[row["id"]] = row["targets"]
        if "calculation" in row:
            owners[row["calculation"]["id"]] = row["targets"]
    for issue in packet["issues"]:
        require(isinstance(issue, dict) and isinstance(issue.get("sources"), list))
        issue["sources"] = list(dict.fromkeys(_inline_source(s, source_ids, refs) for s in issue["sources"]))
        if issue["code"] == "unmapped_goal":
            issue.setdefault("targets", [])
            issue.setdefault("intent", "用户原问")
            if not issue.get("affected"):
                issue["affected"] = list(dict.fromkeys(a["id"] for a in issue["anchors"]))
        else:
            keys = ids(issue["affected"], owners)
            derived = list(dict.fromkeys(q for key in keys for q in owners[key]))
            require(set(ids(issue.setdefault("targets", derived), questions)) == set(derived))
    # A null line denotes an unpriced mandatory item. Its citation may use an
    # authorized E+quote even when the drafter did not register any R for it.
    missing = []
    for check in packet.get("fee_checks", []):
        plan = plans[check["plan_id"]]
        rows = []
        for item in check["items"]:
            if item["line"] is None and isinstance(item["ref"], dict):
                require(set(item) == {"line", "ref", "scope_refs"} and "quote" in item["ref"])
                ids(item["scope_refs"], refs, empty=True)
                src = _inline_source(item["ref"], source_ids, refs)
                missing.append(_issue("missing_charge", plan["targets"], [plan["id"]], [src], "recalculate"))
            else:
                rows.append(item)
        check["items"] = rows
    packet["coverage"] = []  # Compatibility boundary for the common receipt validator only.
    decisions, _, checks, issues = receive(packet, questions, candidates, plans, refs, user_sources, source_ids)
    for item in missing:
        if item not in issues:
            issues.append(item)
    return decisions, goals, checks, issues


def _local_issues(issues, rejected, questions, candidates, plans):
    """A rejected slot and a missing answer may describe the same defect."""
    for error in rejected:
        targets = ids(error["targets"], questions)
        affected = ids(error.get("affected", []), questions.keys() | candidates.keys() | plans.keys(), empty=True)
        local = _issue(error["code"], targets, affected or targets, error.get("sources", []),
                       error.get("next", "repair"))
        if error.get("path"):
            local["path"] = error["path"]
        matches = [i for i in issues if i["code"] in ("missing_answer", "missing_binding")
                   and i["targets"] == targets and i["affected"] == local["affected"]
                   and not i.get("local_code")]
        if len(matches) == 1:
            item = matches[0]
            item["local_code"] = local["code"]
            item["sources"] = list(dict.fromkeys(item["sources"] + local["sources"]))
            if "path" in local:
                item["path"] = local["path"]
        elif local not in issues:
            issues.append(local)


def _fee_issues(plans, claims, checks, issues):
    """A missing or disputed fee blocks strong summaries, not unrelated statements."""
    for pid, plan in plans.items():
        check = checks.get(pid)
        total = plan.get("total")
        if total:
            problem = _fee_problem(plan, check, claims)
            if problem:
                code, src = problem
                issues.append(_issue(code, plan["targets"], [total], src,
                                     "recalculate" if code == "missing_charge" else "stop"))
        elif check:
            missing = [item["ref"] for item in check["items"] if item["line"] is None]
            if missing:
                issues.append(_issue("missing_charge", plan["targets"], [pid], missing, "recalculate"))
        related = [i for i in issues if set(i["targets"]).intersection(plan["targets"])]
        if total and any(pid in i["affected"] or i["code"] == "missing_charge" for i in related):
            if not any(total in i["affected"] for i in related):
                issues.append(_issue("missing_binding", plan["targets"], [total], action="stop"))
        if "subtotal" in plan and not total and any(not item["scope_refs"] for item in plan["items"]):
            if not any({pid, plan["subtotal"]}.intersection(i["affected"]) for i in related):
                issues.append(_issue("missing_binding", plan["targets"], [pid], action="stop"))


def _release(claims, gaps, refs, plans, graph, order, decisions, issues, *, model_review, omitted):
    blocked = {key for issue in issues for key in issue["affected"] if issue["code"] != "unmapped_goal"}
    accepted, prompts = {}, []
    for key, gap in gaps.items():
        if key in omitted:
            continue
        text = gap.get("text")
        require(isinstance(text, str) and text.strip())
        blocked_prompt = any(key in i["affected"] and i["code"] not in
                             ("missing_source", "missing_personal_fact", "source_truncated")
                             for i in issues)
        if not blocked_prompt and decisions.get(key, {}).get("verdict") == "SUPPORTED":
            prompts.append({k: gap[k] for k in ("id", "targets", "field", "text")})
        elif key not in blocked:
            issues.append(_issue("review_invalid" if key not in decisions else "missing_binding",
                                 gap["targets"], [key], action="stop"))
    for key in order:
        if key in omitted:
            continue
        claim = claims[key]
        decision = decisions.get(key, {})
        # R3 keeps a reviewed sentence verbatim. Only R2 requires a retyped condition.
        verdict = decision["verdict"] if model_review and decision else _verdict(claim, decision, issues)
        if not verdict or key in blocked:
            continue
        if any(dep not in accepted or (accepted[dep]["verdict"] == "CONDITIONAL" and verdict != "CONDITIONAL")
               for dep in graph[key]):
            issues.append(_issue("missing_binding", claim["targets"], [key], action="stop"))
            continue
        accepted[key] = {**claim, "verdict": verdict, "evidence": [refs[r] for r in claim["refs"]]}
    # Suppressing a separately approved subtotal also suppresses explanations
    # whose sole provenance would be that unpublished calculation.
    hidden = {p["subtotal"] for p in plans.values() if p.get("total") in accepted
              and p.get("subtotal") in accepted}
    for key in order:
        if key in accepted and graph[key] & hidden:
            hidden.add(key)
    return [accepted[k] for k in claims if k in accepted and k not in hidden], prompts, hidden | omitted


def _result(questions, goals, approved, prompts, issues, review_status):
    rows = []
    for qid, q in questions.items():
        by = [c["id"] for c in approved + prompts if qid in c["targets"]]
        if goals is None:
            coverage = {qid: {"by": by, "state": "answered" if by else "open"}}
        else:
            coverage = {qid: {"by": by, "state": _GOALS[goals[qid]["status"]]}} if qid in goals else {}
        if not coverage and by:
            # A missing completeness verdict must not erase independently approved items.
            state = "partial" if any(k.startswith("C") for k in by) else "waiting"
        else:
            state, by = _outcome(qid, coverage, issues, approved, prompts, set())
        rows.append({**q, "state": state, "by": by})
    complete = bool(rows) and all(q["state"] == "answered" for q in rows)
    return {"answer": "\n\n".join(item["text"] for item in approved + prompts),
            "claims": approved, "gaps": [g["text"] for g in prompts], "gap_items": prompts,
            "questions": rows, "issues": [{**i, "id": f"I{n}"} for n, i in enumerate(issues, 1)],
            "review_complete": review_status == "complete", "review_status": review_status,
            "status": "complete" if complete else "partial" if approved else "needs_input" if prompts else "unverified"}


def publish(*, questions, claims, gaps, refs, review, plans=(), user_sources=None, source_ids=(), rejected=(),
            model_review=False, omitted=frozenset()):
    """Release a single frozen revision. No reviewer-provided prose reaches the answer."""
    initial = {}
    try:
        initial = index(questions)
        active = dict(initial)
        sentences, needs, fees = index(deepcopy(claims)), index(gaps), index(plans)
        for item in sentences.values():
            if not item.get("refs") and item.get("depends_on"):
                item["refs"] = list(dict.fromkeys(r for dep in item["depends_on"] for r in sentences[dep]["refs"]))
        candidates = {**sentences, **needs}
        if candidates:
            graph, order = _dependencies(active, sentences, needs, fees, refs)
            for key, dependencies in graph.items():
                require(all(set(sentences[parent]["targets"]) == set(sentences[key]["targets"])
                            for parent in dependencies))
                sentences[key]["depends_on"] = sorted(dependencies)
        else:
            require(not fees)
            graph, order = {}, []
        decisions, goals, checks, issues = _receipt(
            review, active, candidates, fees, refs, user_sources or {}, source_ids, model_review=model_review)
        _local_issues(issues, rejected, active, candidates, fees)
        _fee_issues(fees, sentences, checks, issues)
        approved, prompts, hidden = _release(sentences, needs, refs, fees, graph, order, decisions, issues,
                                            model_review=model_review, omitted=omitted)
        fee_lines = {c["id"] for c in approved if "calculation" in c}
        for plan in fees.values():
            targets = plan["targets"]
            if plan.get("explanation") == "requested" and not any(
                    c["targets"] == targets and "calculation" not in c and graph[c["id"]] & fee_lines
                    for c in approved):
                issues.append({**_issue("missing_answer", targets, targets, action="stop"), "path": "explanation"})
            if (model_review and "subtotal" in plan and "total" not in plan
                    and not any(g["targets"] == targets for g in prompts)
                    and not any(i["targets"] == targets for i in issues)):
                issues.append({**_issue("missing_answer", targets, targets, action="stop"), "path": "gaps"})
        for qid in active:
            if not any(qid in i["targets"] for i in issues):
                if goals is not None and qid not in goals:
                    issues.append(_issue("review_invalid", [qid], [qid], action="stop"))
                elif not any(qid in c["targets"] for c in approved + prompts):
                    issues.append(_issue("missing_answer", [qid], [qid]))
        complete = (len(approved) + len(prompts) + len(hidden) == len(candidates)
                    and (goals is None or goals.keys() == active.keys()) and len(checks) == len(fees)
                    and not any(i["code"] in {"missing_answer", "unmapped_goal", "review_invalid"} for i in issues))
        return _result(active, goals, approved, prompts, issues, "complete" if complete else "incomplete")
    except (InvalidReview, KeyError, TypeError, AttributeError, IndexError):
        return _result(initial, {}, [], [], [_issue("review_invalid", list(initial), [], action="stop")], "invalid")
