"""V3 task memory. Only view() can project a session into a model-facing draft.

A turn owns immutable originals. Facts are optional pointers to those originals,
never substitutes for them. Session persistence and locking belong to the service.
"""
from copy import deepcopy
from datetime import datetime, timezone
import json
from uuid import uuid4

from . import notes


_SCOPE = ("service", "plan", "channel", "region")
FACT_BYTES = 12_000
_KINDS = {"user": "user", "text": "terms", "image": "observation",
          "web": "web", "correction": "correction"}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _text(value, limit=600):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _task(title="", identifier=None):
    return {"id": identifier or uuid4().hex, "revision": 0, "title": title, "scope": {},
            "facts": [], "open_questions": [], "summary": "", "context_sources": []}


def init(session):
    task = _task("订阅任务 1")
    session.update(active_task=task["id"], tasks={task["id"]: task}, events=[])
    return session


def _current(session, data):
    task = session["tasks"][session["active_task"]]
    revision = data.get("task_revision", task["revision"])
    if (data.get("task_id", task["id"]) != task["id"] or type(revision) is not int
            or revision != task["revision"]):
        raise ValueError("当前任务已变化，请重新核对。")
    return task


def select_task(session, data):
    tid = data.get("task_id")
    if tid is None or tid == "":
        title = data.get("title", "")
        if title != "" and not _text(title, 80):
            raise ValueError("任务名称请控制在 80 字以内。")
        task = _task(title.strip() or f"订阅任务 {len(session['tasks']) + 1}")
        tid = task["id"]
        session["tasks"][tid] = task
    if not isinstance(tid, str) or tid not in session["tasks"]:
        raise ValueError("请选择本会话中的任务。")
    session["active_task"] = tid
    return session


def _corrections(session, task):
    return [e for e in session["events"]
            if e["task_id"] == task["id"] and e["action"] == "correct" and e["active"]]


def _locate(session, task, data):
    source = next((d for t in session["turns"] if t["task_id"] == task["id"]
                   for d in t["sources"] if d["id"] == data.get("source_id")), None)
    if source is None or type(data.get("version", 1)) is not int or data.get("version", 1) != source["version"]:
        raise ValueError("请选择当前任务中的原件及有效版本。")
    old, new, basis = (data.get(k) for k in ("old", "new", "basis"))
    if not all(_text(v) for v in (old, new, basis)) or old.strip() == new.strip() or "█" in old:
        raise ValueError("请核对原值、新值和更正依据。")
    entry = dict(turn=source["turn"], source_id=source["id"], version=source["version"],
                 old=old, new=new, basis=basis, active=True)
    existing = [e for e in _corrections(session, task) if e["source_id"] == source["id"]]
    if source["kind"] == "image":
        if "offset" in data or not _text(data.get("region"), 100):
            raise ValueError("请用 1 至 100 字说明图片中的更正区域。")
        if any(e["region"] == data["region"] for e in existing):
            raise ValueError("此区域已有更正，请先撤回原更正。")
        return {**entry, "region": data["region"]}
    text = source["content"]
    start = data.get("offset", text.find(old))
    if type(start) is not int or start < 0 or not text.startswith(old, start) or "region" in data:
        raise ValueError("更正的文字与所选原件不一致。")
    if "offset" not in data and text.find(old, start + 1) != -1:
        raise ValueError("原件内有多处相同文字，请指定更正位置。")
    if any(start < e["offset"] + len(e["old"]) and start + len(old) > e["offset"] for e in existing):
        raise ValueError("此处已有更正，请先撤回原更正。")
    return {**entry, "offset": start}


def _add_fact(task, statement, refs, kind, status, dependencies, turn):
    row = dict(id=f"F{len(task['facts']) + 1}", statement=statement, sources=refs,
               kind=kind, status=status, dependencies=dependencies, turn=turn)
    task["facts"].append(row)
    return row


def change(session, data):
    """Local confirmation is committed independently of any model response."""
    if "task_id" not in data:
        raise ValueError("请确认要修改的任务。")
    task = _current(session, data)
    action = data.get("action")
    n = len(session["events"]) + 1
    event = {"id": f"L{n}", "task_id": task["id"], "action": action, "at": _now()}
    if action == "correct":
        event.update(_locate(session, task, data), id=f"C{n}")
        affected = [event["source_id"]]
        for f in task["facts"]:
            if event["source_id"] in f["dependencies"]:
                # Restore unresolved notices only after every edit is undone.
                # A withdrawn suggestion must never be revived by a later edit.
                if (f["status"] == "disputed" or f.get("suspended_by")
                        or (f["status"] == "uncertain" and f.get("relation_pending"))):
                    f.setdefault("suspended_by", []).append(event["id"])
                f["status"] = "superseded"
        _add_fact(task, event["new"], [event["id"]], "correction", "active",
                  [event["id"]], event["turn"])
    elif action == "revoke":
        target = next((e for e in _corrections(session, task) if e["id"] == data.get("event_id")), None)
        if not target:
            raise ValueError("请选择当前任务内仍有效的更正。")
        event["event_id"] = target["id"]
        target["active"] = False
        affected = [target["source_id"], target["id"]]
        for f in task["facts"]:
            if target["id"] in f.get("suspended_by", ()):
                f["suspended_by"].remove(target["id"])
                if not f["suspended_by"]:
                    del f["suspended_by"]
                    f["status"] = "uncertain" if f.get("relation_pending") else "disputed"
            elif target["id"] in f["dependencies"] or target["source_id"] in f["dependencies"]:
                # A fact created during the edit may depend on the masked
                # original even if the correction itself was withheld.
                f.pop("suspended_by", None)
                f["status"] = "superseded"
        # The old document becomes readable again, not automatically verified.
    elif action == "dismiss_questions":
        affected = []
        notes.dismiss(task, data.get("turn"))
        event["turn"] = data["turn"]
    elif action == "withdraw":
        fact = next((f for f in task["facts"] if f["id"] == data.get("fact_id")
                     and f["status"] != "superseded"), None)
        if not fact:
            raise ValueError("请选择当前任务内有效的记忆。")
        if fact["kind"] == "correction":
            raise ValueError("请在更正记录中撤回该更正。")
        event["fact_id"] = fact["id"]
        affected = fact["sources"]
        fact["status"] = "superseded"
    else:
        raise ValueError("请选择有效的记忆操作。")
    session["events"].append(event)
    # A local edit invalidates derived summaries and only those question groups
    # that could have seen the edited source. Unrelated selections stay pending.
    notes.invalidate(task, affected)
    task["revision"] += 1
    return session


def _selected(values, allowed, kind):
    if (not isinstance(values, list) or not all(type(x) is kind for x in values)
            or len(set(values)) != len(values) or not set(values) <= set(allowed)):
        raise ValueError("只能选中本任务内有效的历史材料和更正。")
    return set(values)


def _history(turn, edits, permitted):
    docs = []
    for source in turn["sources"]:
        changes = [e for e in edits if e["source_id"] == source["id"]]
        if not changes:
            docs.append({k: deepcopy(v) for k, v in source.items() if k != "captured_at"})
            continue
        if source["kind"] != "image":
            text = source["content"]
            for edit in changes:
                pos = edit["offset"]
                length = len(edit["old"])
                if text[pos:pos + length] != edit["old"]:
                    raise ValueError("原件与更正位置不匹配，请重新核对。")
                text = text[:pos] + "█" * length + text[pos + length:]
            # A corrected URL or title may itself contain the old value.
            masked = {k: source[k] for k in ("id", "turn", "kind", "version", "mode",
                                             "later_observation") if k in source}
            docs.append({**masked, "content": text, "label": "已屏蔽更正片段的原件",
                         "corrected": True})
        for edit in changes:
            if edit["id"] in permitted:
                docs.append({"id": edit["id"], "turn": turn["number"], "version": 1,
                             "kind": "correction", "label": "用户确认的更正", "content": edit["new"],
                             "basis": edit["basis"], "corrects": source["id"],
                             **{k: edit[k] for k in ("region", "offset") if k in edit}})
    return {"number": turn["number"], "mode": turn["mode"]}, docs


def _claim(fact):
    return fact["statement"], tuple(fact["sources"])


def _project(task, docs, notices):
    allowed = {d["id"] for d in docs}
    facts = []
    disputed = {_claim(f) for f in task["facts"] if f["status"] == "disputed"}
    for fact in task["facts"]:
        if fact["status"] == "superseded":
            if fact.get("replaced_by") and set(fact["sources"]) & allowed:
                notices.append("所选历史包含已变更的用户选择或旧观察，不能据此认定当前情况。")
            continue
        # Older saved tasks can contain an active copy of the same dispute.
        # Do not expose it when its disputed counterpart is omitted, either.
        if fact["status"] != "disputed" and _claim(fact) in disputed:
            continue
        if fact.get("relation_pending") and set(fact["relation_sources"]) & allowed:
            notices.append("所选材料的适用版本或变更关系待核实，请回读依据，不能仅凭一方确定。")
        if fact["status"] == "disputed" and set(fact["sources"]) & allowed:
            notices.append("所选材料有尚未解决的争议，请核对适用条件。")
        if not set(fact["dependencies"]) <= allowed:
            continue
        facts.append({k: deepcopy(v) for k, v in fact.items()
                      if k not in ("dependencies", "relation_sources", "conflicts_with")})
    # Bound derived prose independently of originals. Keep disputes, corrections
    # and recent facts first. Even an omitted fact's source remains searchable.
    room, keep = FACT_BYTES, set()
    ordered = sorted(reversed(facts), key=lambda f: (f["status"] != "disputed", f["kind"] != "correction"))
    for fact in ordered:
        size = len(json.dumps(fact, ensure_ascii=False).encode("utf-8"))
        if size <= room:
            keep.add(fact["id"])
            room -= size
    if len(keep) < len(facts):
        notices.append("记忆较长，仅列出部分事实。其余内容可在本轮授权的原件中检索。")
        facts = [f for f in facts if f["id"] in keep]
    context = bool(task["context_sources"]) and set(task["context_sources"]) <= allowed
    return dict(facts=facts, summary=task["summary"] if context else "",
                **notes.project(task, allowed, notices),
                notices=list(dict.fromkeys(notices)))


def view(session, data, materials, scope):
    """Project one authorized task without modifying its state during preview."""
    task = _current(session, data)
    mode = data.get("mode", "normal")
    if mode not in ("normal", "switch", "after") or "correction" in data:
        raise ValueError("请在本机记忆面板确认更正后重新预览。")
    later = data.get("later_observation", False)
    if type(later) is not bool or later and mode != "after":
        raise ValueError("请单独确认操作后的观察是否更晚。")
    turns = [t for t in session["turns"] if t["task_id"] == task["id"]]
    # Older tasks stored the model on individual turns only. A task can
    # summarize any of its turns, so check all of them before reusing it.
    model_changed = not data["demo"] and any(
        item.get("profile_id", "") != data.get("profile_id", "")
        or (item.get("model") and data.get("model") and item["model"] != data["model"])
        for item in [task, *turns] if "demo" in item)
    changed = (model_changed
               or any(scope.get(k) and v and scope[k].casefold() != v.casefold()
                      for k, v in task["scope"].items())
               or any(k in task and task[k] != data[k] for k in ("demo", "recipient")))
    if changed or mode == "switch":
        if mode == "after":
            raise ValueError("任务或模型接收方发生变化，请先切换任务。")
        task = _task()
        mode = "switch"
        turns = []
    chosen = _selected(data.get("history_selection", []), (t["number"] for t in turns), int)
    if "include_history" in data:
        raise ValueError("请逐轮选择可回读的历史。")
    if mode == "after" and (not chosen or data.get("same_subscription") is not True):
        raise ValueError("请选中历史并确认是同一订阅、同一次操作。")
    edits = [e for e in _corrections(session, task) if e["turn"] in chosen]
    ids = [e["id"] for e in edits]
    permitted = _selected(data.get("correction_selection", ids), ids, str)
    history, previous, notices = [], [], []
    for t in turns:
        if t["number"] in chosen:
            h, docs = _history(t, edits, permitted)
            history.append(h)
            previous.extend(docs)
    if edits:
        notices.append("已移除被更正的原文或图片，只有选中的用户更正可用。")
    if mode == "after" and not later:
        notices.append("同一订阅已确认，观察先后未知。不能按上传顺序确定最新状态。")
    memo = _project(task, previous, notices)
    # Historical context is visible in the preview, never added to web permissions.
    memo["scope"] = {k: t["scope"][k] for t in turns if t["number"] in chosen
                     for k in _SCOPE if t["scope"].get(k)}
    number = len(session["turns"]) + 1
    attrs = dict(turn=number, mode=mode, same_subscription=mode == "after",
                 later_observation=later, version=1)
    current = []
    if data["message"].strip():
        current.append(dict(id=f"U{number}", label="用户原话", kind="user",
                            content=data["message"], **attrs))
    pos = sum(len(t["materials"]) for t in session["turns"])
    for index, item in enumerate(materials, 1):
        item.update(id=f"E{pos + index}", version=1, turn=number)
        current.append({**item, **attrs})
    return dict(task_id=task["id"], task_revision=task["revision"], mode=mode, number=number,
                history=history, history_selection=sorted(chosen), correction_selection=sorted(permitted),
                same_subscription=mode == "after", later_observation=later, notices=memo["notices"],
                documents=current + previous, memory=memo)


def _refs(values, allowed):
    if not isinstance(values, list) or not 1 <= len(values) <= 24:
        raise ValueError
    result = _selected(values, allowed, str)
    return sorted(result)


def _replayed(prior, current, visible, turn, claim, kind, status):
    # A visible successor can legitimately repeat its old pointer. Check
    # both ends of the committed link; a guessed stale ID grants no access.
    return (current is not None and (current["id"] in visible or current["turn"] == turn)
            and prior["status"] == "superseded" and current.get("replaces") == prior["id"]
            and _claim(current) == claim and current["kind"] == kind and current["status"] == status)


def _conflict_targets(item, available, by_id, refs):
    """A source can contain many unrelated facts. Only named facts can change."""
    if "conflicts_with" not in item:
        return []
    if "replaces" in item:
        raise ValueError
    ids = _refs(item["conflicts_with"], available)
    for key in ids:
        prior = by_id[key]
        if (prior["status"] == "superseded" or prior["kind"] == "correction"
                or not set(prior["sources"]) <= set(refs)):
            raise ValueError
    return ids


def _suggestions(task, draft, memo, docs, seen):
    """Validate an optional projection. Reject it atomically, never the approved answer."""
    if not isinstance(memo, dict) or not seen:
        raise ValueError
    facts, questions = memo.get("facts", []), memo.get("open_questions", [])
    if (not isinstance(facts, list) or len(facts) > 32 or not isinstance(questions, list)
            or len(questions) > notes.MAX_QUESTIONS or any(not _text(v) for v in questions)):
        raise ValueError

    # Even an innocent-looking derived summary can repeat other material from this turn.
    # Require all dependencies of the original prompt and of any supplied memory.
    dependencies = sorted(docs)
    summary = memo.get("summary")
    if summary is not None:
        if not isinstance(summary, dict) or not _text(summary.get("text"), 1500):
            raise ValueError
        _refs(summary.get("sources"), seen)

    available = {f["id"] for f in draft["memory"]["facts"]}
    by_id = {f["id"]: f for f in task["facts"]}
    for item in facts:
        if not isinstance(item, dict) or not _text(item.get("statement")):
            raise ValueError
        refs = _refs(item.get("sources"), seen)
        kinds = {_KINDS[docs[key]["kind"]] for key in refs}
        # Origin labels are determined by the records, not by a proposed model label.
        kind = next(iter(kinds)) if len(kinds) == 1 else "mixed"
        if kind == "user" and item.get("kind") in ("assumption", "choice", "observation"):
            kind = item["kind"]
        status = item.get("status", "active")
        if status not in ("active", "uncertain", "disputed"):
            raise ValueError
        claim = item["statement"], tuple(refs)
        matches = [f for f in task["facts"] if f["status"] != "superseded" and _claim(f) == claim]
        conflicts = _conflict_targets(item, available, by_id, refs)
        # A misplaced state label expresses doubt, not permission to edit
        # existing facts. Keep a source-bound notice for partial selections.
        pending = status != "disputed" and (item.get("kind") == "disputed" or bool(conflicts))
        relation_sources = set(refs)
        target = item.get("replaces")
        if target is not None:
            if not isinstance(target, str) or target not in by_id:
                raise ValueError
            prior = by_id[target]
            current = by_id.get(prior.get("replaced_by"))
            if _replayed(prior, current, available, draft["number"], claim, kind, status):
                continue
            if target not in available or prior["status"] == "superseded":
                raise ValueError
            # A reviewer cannot unilaterally revoke terms or a confirmed correction.
            choice = (kind in ("user", "choice", "assumption") and prior["kind"] in ("user", "choice", "assumption")
                      and f"U{draft['number']}" in refs)
            observation = (draft["later_observation"] and prior["kind"] == "observation"
                           and kind == "observation" and any(docs[k]["turn"] == draft["number"] for k in refs))
            if (not pending and (choice or observation) and prior["status"] != "disputed" and status != "disputed"
                    and not any(f["status"] == "disputed" for f in matches)):
                prior.update(status="superseded", replaced_by=f"F{len(task['facts']) + 1}")
            else:
                pending = True
                relation_sources.update(prior["sources"])
                target = None
        if pending:
            status = "uncertain"
        if status == "disputed":
            disputed = [by_id[key] for key in conflicts]
            disputed.extend(f for f in matches if f["turn"] == draft["number"])
            for f in disputed:
                f["status"] = "disputed"
                f.pop("relation_pending", None)
                f.pop("relation_sources", None)
        # Repeating a pending or contested claim cannot make it authoritative.
        if any(f["status"] == "disputed" for f in matches):
            continue
        if not target and status != "disputed" and any(
                f.get("relation_pending") or (not pending and f["status"] == status) for f in matches):
            continue
        saved = _add_fact(task, item["statement"], refs, kind, status, dependencies, draft["number"])
        by_id[saved["id"]] = saved
        if target:
            saved["replaces"] = target
        elif pending:
            saved.update(relation_pending=True, relation_sources=sorted(relation_sources))
        elif conflicts:
            saved["conflicts_with"] = conflicts


def commit(session, draft, result):
    """Append one immutable turn to a service-owned copy after a fresh version check."""
    number = draft["number"]
    if number != len(session["turns"]) + 1 or draft.get("id", session["id"]) != session["id"]:
        raise ValueError("会话记录已变化，请重新预览。")
    if draft["mode"] == "switch":
        if draft["task_id"] in session["tasks"] or draft["task_revision"] != 0:
            raise ValueError("新建任务与历史任务冲突。")
        task = _task(f"订阅任务 {len(session['tasks']) + 1}", draft["task_id"])
    else:
        task = deepcopy(_current(session, draft))

    result = dict(result)
    memo = result.pop("memory", None)
    pages = [{**d, "version": 1} for d in result.pop("sources", [])]
    if any(p["kind"] != "web" or p["turn"] != number or p["id"] != f"W{number}_{i}"
           for i, p in enumerate(pages, 1)):
        raise ValueError("网页来源与本轮不匹配。")
    docs = {d["id"]: d for d in [*draft["documents"], *pages]}
    if len(docs) != len(draft["documents"]) + len(pages):
        raise ValueError("重复的证据编号。")

    review = result.get("review", {})
    approved = review.get("decision") == "approve" and review.get("scope", "full") == "full"
    facts_changed = False
    pending = memo if approved else None
    if pending is not None:
        updated = deepcopy(task)
        try:
            seen = _selected(result.get("read_sources", []), docs, str)
            _suggestions(updated, draft, pending, docs, seen)
        except (TypeError, KeyError, ValueError):
            result["memory_status"] = "skipped"
            pending = None
        else:
            facts_changed = updated["facts"] != task["facts"]
            task = updated
    changes = notes.advance(task, draft, pending, sorted(docs))
    if facts_changed:
        changes["facts"] = "updated"
    result["memory_changes"] = changes
    if any(value in ("updated", "cleared") for value in changes.values()):
        result["memory_status"] = "updated"
    elif changes["summary"] == "stale":
        result.setdefault("memory_status", "stale")
    result.setdefault("memory_status", "unchanged")
    task["scope"].update({k: draft["scope"][k] for k in _SCOPE if draft["scope"].get(k)})
    task.update(revision=task["revision"] + 1, demo=draft["demo"], recipient=draft["recipient"])
    task.update({k: draft[k] for k in ("model", "profile_id") if k in draft})
    captured = _now()
    turn = {k: deepcopy(draft[k]) for k in (
        "number", "task_id", "mode", "message", "model", "profile_id", "recipient", "demo", "scope", "materials",
        "same_subscription", "later_observation", "history_selection", "correction_selection", "skill_version"
    ) if k in draft}
    # The preview carries content once, in documents. Rehydrate display metadata
    # by immutable id so identical attachments still retain different identities.
    for item in turn["materials"]:
        item["content"] = docs[item["id"]]["content"]
    turn.update(result=result, history_size=len(draft["history"]), captured_at=captured,
                sources=[{**d, "captured_at": captured} for d in docs.values() if d["turn"] == number])
    session["turns"].append(turn)
    session["active_task"] = task["id"]
    session["tasks"][task["id"]] = task
    return session
