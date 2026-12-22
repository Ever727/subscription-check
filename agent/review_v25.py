"""Strict receipt of independent V2.5 judgments. The reviewer never supplies display text."""

from .reviewer import VERDICTS


STATES = {"open", "answered", "conditional", "partial", "waiting", "conflict", "unverified"}
PROBLEMS = {"invalid_argument", "ambiguous_reference", "missing_binding", "wrong_applicability",
            "missing_charge", "wrong_period", "unmapped_goal", "missing_answer", "unread_source",
            "source_truncated", "missing_personal_fact", "missing_source", "conflict",
            "permission_denied", "review_invalid", "transport_error", "budget_stop"}
NEXT = {"ask_user", "repair", "investigate", "read", "read_evidence", "request_search",
        "request_permission", "stop", "clarify", "review", "recalculate"}


class InvalidReview(ValueError):
    """No new approval may be derived from a corrupt packet."""


def require(test):
    if not test:
        raise InvalidReview("审查编号、原文或判定格式不符。")


def index(rows, key="id", *, known=None):
    require(isinstance(rows, (list, tuple)))
    result = {}
    for row in rows:
        require(isinstance(row, dict))
        name = row.get(key)
        require(isinstance(name, str) and name and name not in result)
        require(known is None or name in known)
        result[name] = row
    return result


def ids(values, known, *, empty=False):
    require(isinstance(values, list) and (values or empty))
    require(all(isinstance(k, str) and k in known for k in values))
    require(len(values) == len(set(values)))
    return values


def _anchor_key(anchors):
    return frozenset((a.get("id"), a.get("offset"), a["quote"]) for a in anchors)


def _identify_goal(issue, questions, user_sources):
    """Use only user text to create an ID. Reviewer prose is not a publishable intent."""
    anchors = issue.get("anchors")
    require(isinstance(anchors, list) and 0 < len(anchors) <= 10)
    require(isinstance(issue.get("intent"), str) and issue["intent"].strip())
    resolved = []
    for anchor in anchors:
        require(isinstance(anchor, dict) and {"id", "quote"} <= anchor.keys() <= {"id", "quote", "offset"})
        name, quote = anchor["id"], anchor["quote"]
        require(isinstance(name, str) and isinstance(quote, str) and quote.strip() and len(quote) <= 600)
        content = user_sources.get(name, "")
        start = anchor.get("offset", content.find(quote))
        require(type(start) is int and start >= 0 and content.startswith(quote, start))
        require("offset" in anchor or content.find(quote, start + 1) == -1)
        resolved.append({**anchor, "offset": start})
    key = _anchor_key(resolved)
    require(len(resolved) == len(key))
    for qid, q in questions.items():
        existing = _anchor_key(q["anchors"])
        if existing == key or existing == _anchor_key(anchors):
            return qid
    qid = "Q" + str(max((int(k[1:]) for k in questions), default=0) + 1)
    questions[qid] = {"id": qid, "anchors": resolved,
                      "intent": "、".join(a["quote"] for a in anchors)}
    return qid


def _issue_list(rows, questions, candidates, plans, refs, user_sources, source_ids):
    require(isinstance(rows, list))
    existing_questions = set(questions)
    known = {**questions, **candidates, **plans}
    sources = set(source_ids) | set(user_sources) | set(refs) | {x["id"] for x in refs.values()}
    calculations = {row["calculation"]["id"]: key for key, row in candidates.items()
                    if "calculation" in row}
    output = []
    for row in rows:
        require(isinstance(row, dict) and isinstance(row.get("code"), str) and row["code"] in PROBLEMS)
        require(isinstance(row.get("next"), str) and row["next"] in NEXT)
        new = row["code"] == "unmapped_goal"
        fields = {"code", "targets", "affected", "sources", "next"}
        require(set(row) == (fields | {"intent", "anchors"} if new else fields))
        targets = ids(row["targets"], existing_questions, empty=new)
        ids(row["sources"], sources, empty=True)
        affected = ids(row["affected"], known.keys() | calculations.keys() | (sources if new else set()),
                       empty=not new)
        affected = [calculations.get(key, key) for key in affected]
        require(len(set(affected)) == len(affected))
        if new:
            require(not targets)
            targets = [_identify_goal(row, questions, user_sources)]
        else:
            for key in affected:
                owner = known[key].get("targets", [key])
                require(set(targets).intersection(owner))
        item = {"code": row["code"], "targets": targets, "affected": affected,
                "sources": row["sources"], "next": row["next"]}
        if item not in output:
            output.append(item)
    return output


def _conflicts(decisions, candidates, refs, issues):
    """Only a verdict with two different, located excerpts may assert a conflict."""
    conflicts = set()
    for key, row in decisions.items():
        opposing = row.get("opposing_refs", [])
        own = candidates[key].get("refs", [])
        if (set(own).intersection(opposing)
                and len({refs[k]["quote"].strip() for k in opposing}) >= 2):
            conflicts.add(key)
            issues.append({"code": "conflict", "targets": candidates[key]["targets"],
                           "affected": [key], "sources": opposing, "next": "ask_user"})
    return conflicts


def receive(review, questions, candidates, plans, refs, user_sources, source_ids):
    """Validate all names against the frozen batch before acting on any verdict."""
    require(isinstance(review, dict) and {"decisions", "coverage", "issues"} <= review.keys()
            <= {"decisions", "coverage", "issues", "fee_checks"})
    decisions = index(review["decisions"], known=candidates)
    optional = {"CONDITIONAL": {"condition"}, "CONFLICTING": {"opposing_refs"}}
    for row in decisions.values():
        verdict = row.get("verdict")
        require(isinstance(verdict, str) and verdict in VERDICTS)
        require(set(row) <= {"id", "verdict"} | optional.get(verdict, set()))
        if "opposing_refs" in row:
            ids(row["opposing_refs"], refs, empty=True)
        if "condition" in row:
            require(isinstance(row["condition"], str))
    coverage = index(review["coverage"], "target", known=questions)
    for qid, row in coverage.items():
        require(set(row) == {"target", "state", "by"})
        require(isinstance(row["state"], str) and row["state"] in STATES)
        for key in ids(row["by"], candidates, empty=True):
            require(qid in candidates[key]["targets"])
    checks = index(review.get("fee_checks", []), "plan_id", known=plans)
    for check in checks.values():
        require(set(check) == {"plan_id", "items", "unresolved", "excluded"})
        require(all(isinstance(check[k], list) for k in ("items", "unresolved", "excluded")))
        seen = set()
        for row in check["items"]:
            require(isinstance(row, dict) and set(row) == {"line", "ref", "scope_refs"})
            line = row["line"]
            if line is not None:
                require(isinstance(line, str) and line in candidates and line not in seen)
                seen.add(line)
            ids([row["ref"]], refs)
            ids(row["scope_refs"], refs, empty=True)
    issues = _issue_list(review["issues"], questions, candidates, plans, refs, user_sources, source_ids)
    verified = []
    conflicts = _conflicts(decisions, candidates, refs, verified)
    for issue in issues:
        if issue["code"] == "conflict":
            if issue["affected"] and set(issue["affected"]) <= conflicts:
                continue
            issue["code"] = "missing_binding"
        verified.append(issue)
    return decisions, coverage, checks, verified
