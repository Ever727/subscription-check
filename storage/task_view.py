"""Build the only history the experimental runtime is allowed to use."""
from uuid import uuid4

from agent.state import CONTRACT, REVISIONS, correction_source, project, rebuild


def _selection(data, available):
    selected = data.get("history_selection", [])
    if (not isinstance(selected, list) or any(type(n) is not int for n in selected)
            or len(selected) != len(set(selected)) or not set(selected) <= set(available)):
        raise ValueError("只能选择当前任务中已有的轮次。")
    if "include_history" in data:
        include = data["include_history"]
        if type(include) is not bool:
            raise ValueError("历史选择无效。")
        expected = set(available) if include else set()
        if "history_selection" in data and set(selected) != expected:
            raise ValueError("历史选择不一致，请重新选择。")
        return expected
    return set(selected)


def _sources(turn):
    if turn["message"]:
        yield {"source_id": turn["user_source_id"], "version": 1, "content": turn["message"], "kind": "user"}
    yield from turn["materials"]
    yield from turn.get("sources", ())


def _correction(data, history):
    raw = data.get("correction")
    fields = {"old", "new", "basis"}
    if (not isinstance(raw, dict) or set(raw) - fields - {"source_id", "version", "offset", "region"}
            or any(not isinstance(raw.get(k), str) or not raw[k].strip() or len(raw[k]) > 600 for k in fields)
            or raw["old"] == raw["new"] or "█" in raw["old"]):
        raise ValueError("请核对更正的原值、新值和依据。")
    matches = []
    for turn in history:
        for item in _sources(turn):
            if "source_id" in raw and raw["source_id"] != item["source_id"]:
                continue
            target = {"source_id": item["source_id"], "version": item["version"], "turn_id": turn["number"]}
            if "version" in raw and (type(raw["version"]) is not int or raw["version"] != item["version"]):
                continue
            if item["kind"] == "image":
                region = raw.get("region")
                if ("source_id" in raw and "offset" not in raw and isinstance(region, str)
                        and 0 < len(region.strip()) <= 100):
                    matches.append({**target, "region": region})
                continue
            if "region" in raw:
                continue
            content = item["content"]
            offset = raw.get("offset", content.find(raw["old"]))
            if (type(offset) is int and 0 <= offset < len(content) and content.startswith(raw["old"], offset)):
                if "offset" not in raw and content.find(raw["old"], offset + 1) >= 0:
                    raise ValueError("同一原件内有多处相同文字，请指定更正位置。")
                matches.append({**target, "offset": offset})
    if len(matches) != 1:
        raise ValueError("请在已选历史中唯一定位要更正的原件和位置。")
    return {**{k: raw[k] for k in fields}, **matches[0], "replacement_id": uuid4().hex}


def _history(turn):
    return {**{k: turn[k] for k in ("number", "user_source_id", "message", "materials", "mode")},
            "sources": ([correction_source(turn["correction"])] if turn.get("correction") else [])
                       + turn["result"]["state"].get("sources", [])}


def _mask(item, invalid):
    edits = [e for e in invalid if e["source_id"] == item["source_id"]]
    if not edits:
        return item
    if item["kind"] not in {"text", "user"}:
        return None
    text = item["content"]
    for edit in edits:
        start = edit["offset"]
        end = start + len(edit["quote"])
        if item["content"][start:end] != edit["quote"]:
            raise ValueError("更正位置已失效，请重新核对。")
        # Preserve original character offsets for unaffected adjacent terms.
        text = text[:start] + "█" * (end - start) + text[end:]
    return {**item, "content": text}


def _filter_history(history, invalid):
    """Keep original bytes locally. Exclude images that cannot be separated."""
    result = []
    for row in history:
        entry = {**row, "materials": [], "sources": []}
        for item in _sources(row):
            filtered = _mask(item, invalid)
            if item["kind"] == "user":
                entry["message"] = filtered["content"]
            elif filtered is not None:
                entry["sources" if item["kind"] in ("correction", "web") else "materials"].append(filtered)
        if entry["message"] or entry["materials"] or entry["sources"]:
            result.append(entry)
    return result


def preview_task(session, data, mode, scope, materials):
    turns = session["turns"]
    last = turns[-1]["task_id"] if turns else None
    task = [t for t in turns if t["task_id"] == last]
    changed = any(t["scope"].get(k) and scope.get(k)
                  and t["scope"][k].casefold() != scope[k].casefold()
                  for t in task for k in ("service", "plan", "region", "channel"))
    if mode == "switch" or changed:
        if mode in ("correction", "after"):
            raise ValueError("订阅范围已改变，请新建任务。")
        task, last, mode = [], None, "switch"
    selected = _selection(data, [t["number"] for t in task])
    if mode in ("after", "correction") and not selected:
        raise ValueError("请选中需要核对的同一订阅历史。")
    if mode == "after" and data.get("same_subscription") is not True:
        raise ValueError("请先确认操作后页面属于同一次订阅任务。")
    later = data.get("later_observation", False)
    if type(later) is not bool or later and mode != "after":
        raise ValueError("只能对操作后页面确认先后顺序。")
    state = rebuild(task, last or uuid4().hex)
    history = [_history(t) for t in task if t["number"] in selected]
    # An omitted correction must not revive old data or disclose the new value.
    invalid = [{**t["correction"], "quote": t["correction"]["old"]} for t in task if t.get("correction")]
    for fact in state["facts"].values():
        if fact["validity"] in ("pending", "superseded"):
            invalid.extend(fact["refs"])
    filtered = _filter_history(history, invalid)
    correction = _correction(data, filtered) if mode == "correction" else None
    if correction:
        invalid.append({**correction, "quote": correction["old"]})
        filtered = _filter_history(history, invalid)
    notices = []
    if filtered != history:
        notices.append("已排除已更正或失效的文字和图片，请选择相应的更正记录或补充有效材料。")
    allowed = {(item["source_id"], item["version"]): item for row in filtered for item in _sources(row)}
    view = project(state, allowed, preserve_questions=session.get("contract_version") in REVISIONS)
    for fact in state["facts"].values():
        if fact["validity"] == "disputed" and any(
                (r["source_id"], r["version"]) in allowed for r in fact["refs"]):
            notices.append("所选材料含待核实的矛盾记录，尚不能确定先后顺序。")
            break
    for item in materials:
        item.update(source_id=uuid4().hex, version=1)
    return {**view, "v25": True, "controlled": True, "contract_version": session.get("contract_version", CONTRACT),
            "number": len(turns) + 1, "user_source_id": uuid4().hex,
            "task_id": state["task_id"], "task_revision": state["revision"],
            "mode": mode, "history": filtered, "correction": correction,
            "same_subscription": mode == "after", "later_observation": later, "notices": notices}
