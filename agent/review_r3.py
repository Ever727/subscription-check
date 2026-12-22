"""R3 semantic decisions. Model prose never replaces a frozen answer or citation."""

from copy import deepcopy

from . import release_r2
from .publication import _issue
from .review_v25 import ids, index, require


def _note(row):
    note = {}
    for key in ("reason", "suggestion"):
        if key in row:
            value = row[key]
            require(isinstance(value, str) and len(value) <= 800)
            note[key] = value
    return note


def _regroup(questions, candidates, rows, omitted):
    """Bind optional model-selected subquestions within fresh, independent goals.

    Invalid or incomplete suggestions leave the original grouping in place.
    They cannot add text, grant approval, or alter a calculation dependency.
    """
    for q in tuple(questions):
        if len(q["anchors"]) != 1:
            continue
        parent, = q["anchors"]
        parts = {}
        for key, item in candidates.items():
            if key in omitted or item["targets"] != [q["id"]]:
                continue
            quote = rows.get(key, {}).get("anchor")
            if (item.get("depends_on") or not isinstance(quote, str) or not quote.strip()
                    or quote not in parent["quote"] or parent["quote"].find(quote) != parent["quote"].rfind(quote)):
                break
            parts.setdefault(quote, []).append(item)
        else:
            if len(parts) < 2:
                continue
            for n, (quote, items) in enumerate(parts.items()):
                offset = parent["offset"] + parent["quote"].index(quote)
                group = q if not n else {"id": f"Q{len(questions)+1}"}
                group.update(anchors=[dict(parent, offset=offset, quote=quote)], intent=quote)
                if n:
                    questions.append(group)
                for item in items:
                    item["targets"] = [group["id"]]


def publish(*, review, batch, feedback, questions, claims, gaps, refs, fresh=False, **context):
    """Bind decisions to the one outstanding request and compile the local release set.

    Q states and reverse edges are derived locally. Negative or missing decisions
    cannot authorize an item. Natural-language feedback lives only for this turn.
    """
    require(isinstance(batch, str) and batch and review.get("batch") == batch)
    require({"batch", "review"} <= review.keys() <=
            {"batch", "review", "feedback", "missing", "fee_checks"})
    questions, claims, gaps = deepcopy((questions, claims, gaps))
    sentences = index(claims)
    candidates = {**sentences, **index(gaps)}
    rows = index(review["review"], known=candidates)
    notes = index(review.get("feedback", []), known=rows)
    decisions, issues, omitted = [], [], set()
    goals = index(questions)
    for key, row in rows.items():
        item = candidates[key]
        status = row["status"]
        require(set(row) <= {"id", "status", "reason", "suggestion", "depends_on", "condition", "anchor"})
        # A reviewer may volunteer a paraphrase. It is not a span locator,
        # permission, nor an addition to the text presented to the user.
        require("condition" not in row or isinstance(row["condition"], str))
        require(status in {"supported", "conditional", "revise", "reject", "omit"})
        if key in notes:
            require(set(notes[key]) <= {"id", "reason", "suggestion"})
        if "depends_on" in row:
            # Only add edges. No change to the calculator's own dependency graph.
            require(key in sentences and "calculation" not in item)
            parents = ids(row["depends_on"], sentences, empty=True)
            item["depends_on"] = list(dict.fromkeys([*item.get("depends_on", []), *parents]))
        if status in {"supported", "conditional"}:
            require(status == "supported" or key in sentences)
            decisions.append({"id": key, "verdict": status.upper()})
        elif status == "omit":
            # A duplicate sentence or an unnecessary prompt may be skipped. A
            # missing mandatory line must still block every total that uses it.
            require("calculation" not in item)
            omitted.add(key)
        else:
            can_edit = status == "revise" and "calculation" not in item
            issues.append(_issue("wrong_applicability", item["targets"], [key], item.get("refs", []),
                                 "repair" if can_edit else "stop"))
            if can_edit:
                feedback[key] = {**_note(notes.get(key, {})), **_note(row)}

    # A reviewer can flag an omitted part of the question without having to
    # reconstruct coverage for every correctly registered goal.
    require(isinstance(review.get("missing", []), list))
    for missing in review.get("missing", []):
        require(isinstance(missing, dict))
        sources = missing.get("sources", [])
        if "id" in missing:
            key = missing["id"]
            require(key in goals)
            issues.append(_issue("missing_answer", [key], [key], sources))
        else:
            anchors = missing["anchors"]
            key = tuple((a["id"], a["quote"]) for a in anchors)
            issues.append({"code": "unmapped_goal", "anchors": anchors, "sources": sources,
                           "next": "repair"})
        feedback[key] = _note(missing)

    if (fresh and not context.get("plans") and not context.get("rejected") and not issues
            and len(decisions) + len(omitted) == len(candidates)):
        _regroup(questions, candidates, rows, omitted)

    packet = {"decisions": decisions, "issues": issues,
              "fee_checks": review.get("fee_checks", [])}
    return release_r2.publish(questions=questions, claims=claims, gaps=gaps, refs=refs,
                              review=packet, model_review=True, omitted=omitted, **context)
