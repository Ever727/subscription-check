"""Small optional task notes. A summary is fresh for one turn only.

A question group belongs to the complete authorized input that produced it.
Only a group actually presented to a reviewer can be replaced by that reviewer.
"""
from copy import deepcopy

MAX_QUESTIONS = 12


def groups(task):
    if "question_groups" in task:
        return task["question_groups"]
    # Old records do not store the originating turn. Never infer one from an ID.
    if task.get("open_questions") and task.get("context_sources"):
        return [dict(turn=0, sources=task["context_sources"], items=task["open_questions"])]
    return []


def _store(task, records):
    task["question_groups"] = records
    task["open_questions"] = [text for g in records for text in g["items"]]


def dismiss(task, turn):
    records = groups(task)
    if type(turn) is not int or not any(g["turn"] == turn for g in records):
        raise ValueError("请选择仍待核实的问题。")
    _store(task, [g for g in records if g["turn"] != turn])


def invalidate(task, affected=()):
    changed = set(affected)
    _store(task, [g for g in groups(task) if not changed.intersection(g["sources"])])
    task.update(summary="", context_sources=[])
    task.pop("previous_summary", None)
    task.pop("summary_turn", None)


def _visible(task, allowed):
    budget = MAX_QUESTIONS
    for g in reversed(groups(task)):
        if g["sources"] and set(g["sources"]) <= allowed:
            size = len(g["items"])
            if size <= budget:
                budget -= size
                yield g


def project(task, allowed, notices):
    rows = list(_visible(task, allowed))
    if len(rows) < sum(bool(g["sources"]) and set(g["sources"]) <= allowed for g in groups(task)):
        notices.append("待核事项较多，仅列出部分。其他问题仍保留在会话中。")
    data = {"open_questions": [text for row in rows for text in row["items"]]}
    if rows:
        data["question_turns"] = [row["turn"] or None for row in rows for _ in row["items"]]
    return data


def advance(task, draft, proposal=None, sources=()):
    """New questions and summary have already been validated by the caller."""
    proposal = proposal or {}
    current = groups(task)
    changes = {"facts": "unchanged", "summary": "unchanged",
               "open_questions": "retained" if current else "unchanged"}
    if "open_questions" in proposal:
        allowed = {d["id"] for d in draft["documents"]}
        visible = {g["turn"] for g in _visible(task, allowed)}
        current = [g for g in current if g["turn"] not in visible]
        if proposal["open_questions"]:
            current.append(dict(turn=draft["number"], sources=list(sources),
                                items=list(proposal["open_questions"])))
            changes["open_questions"] = "updated"
        elif visible:
            changes["open_questions"] = "cleared"
    _store(task, current)
    if proposal.get("summary"):
        task.update(summary=proposal["summary"]["text"], summary_turn=draft["number"],
                    context_sources=list(sources))
        task.pop("previous_summary", None)
        changes["summary"] = "updated"
    elif task["summary"]:
        task["previous_summary"] = dict(text=task["summary"], turn=task.pop("summary_turn", None),
                                        sources=task["context_sources"])
        task.update(summary="", context_sources=[])
        changes["summary"] = "stale"
    return changes


def rollback(task, prior, turn):
    """Restore the prior projection only, keeping the new immutable turn and task version."""
    for key in ("facts", "summary", "context_sources", "open_questions", "question_groups",
                "summary_turn", "previous_summary"):
        if prior and key in prior:
            task[key] = deepcopy(prior[key])
        else:
            task.pop(key, None)
    if not prior:
        task.update(facts=[], summary="", context_sources=[], open_questions=[])
    turn["result"].update(memory_status="skipped", memory_changes=advance(task, {"documents": []}))
