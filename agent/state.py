"""Task-local state. Apply invalidations before constructing any outbound view."""
import re
from collections import defaultdict, deque
from copy import deepcopy

from .evidence import EvidenceError

CONTRACT = "v2.5"
SNAPSHOT = "agent-v2.5"
R2 = "v2.5-r2"
R2_SNAPSHOT = "agent-v2.5-r2"
R3 = "v2.5-r3"
R3_SNAPSHOT = "agent-v2.5-r3"
REVISIONS = (R2, R3)
SNAPSHOTS = {CONTRACT: SNAPSHOT, R2: R2_SNAPSHOT, R3: R3_SNAPSHOT}


def correction_source(change):
    return {"source_id": change["replacement_id"], "version": 1, "kind": "correction",
            "label": "用户确认的识别更正", "content": change["new"], "basis": change["basis"]}


def empty(task_id):
    return {"task_id": task_id, "revision": 0, "questions": {}, "facts": {}, "nodes": {}}


def affected_by(nodes, changed):
    """Validate the dependency DAG, then walk actual consumers of changed nodes."""
    children = defaultdict(set)
    pending = {}
    for key, node in nodes.items():
        parents = set(node.get("depends_on", ()))
        if not parents <= nodes.keys():
            raise EvidenceError("stale_reference", "依赖不存在或来自另一任务。")
        pending[key] = len(parents)
        for parent in parents:
            children[parent].add(key)
    queue = deque(key for key, n in pending.items() if not n)
    affected = set(changed)
    if not affected <= nodes.keys():
        raise EvidenceError("stale_reference", "已变更对象不属于本任务。")
    while queue:
        key = queue.popleft()
        for child in children[key]:
            if key in affected:
                affected.add(child)
            pending[child] -= 1
            if not pending[child]:
                queue.append(child)
    if any(pending.values()):
        raise EvidenceError("cyclic_dependency", "事实或结论存在循环依赖。")
    return affected


def _same_field(a, b):
    keys = ("subject", "attribute", "role", "scope")
    return all(a.get(key) and a[key] == b.get(key) for key in keys)


def intersects(a, b):
    if (a["source_id"], a["version"]) != (b["source_id"], b["version"]):
        return False
    if "region" in a or "region" in b:
        return True
    return (a["offset"] < b["offset"] + len(b["quote"]) and
            b["offset"] < a["offset"] + len(a["quote"]))


def claim_nodes(task, delta, claims, *, rebind=False):
    """Capture source and calculation dependencies, including server-generated lines."""
    ids = {c["id"]: f'{delta["revision"]}:{c["id"]}' for c in claims}
    facts = list(task["facts"]) + [op["new"] for op in delta["fact_changes"] if "new" in op]
    questions = {q["id"]: q["question_id"] for q in delta["questions"]}
    nodes = []
    for claim in claims:
        refs = [{k: ref[k] for k in ("source_id", "version", "offset", "quote", "region") if k in ref}
                for ref in claim["evidence"]]
        parents = [ids[key] for key in claim["depends_on"]]
        parents.extend(f["fact_id"] for f in facts if any(
            intersects(c, r) for c in refs for r in f["refs"]))
        node = {"id": ids[claim["id"]], "task_id": task["task_id"], "refs": refs,
                "questions": [questions[q] for q in claim["targets"]], "depends_on": parents}
        nodes.append(node)
        # Revised protocols can also re-read a paraphrase’s sole source. Only the original
        # passage is retained for fresh review, never the generated prose.
        if (len(claim["targets"]) == len(refs) == 1 and not parents and not claim.get("calculation")
                and claim["verdict"] == "SUPPORTED" and claim["evidence"][0]["kind"] == "text"
                and (rebind or claim["text"] == refs[0]["quote"])):
            for q in delta["questions"]:
                if q["question_id"] in node["questions"] and q["state"] == "answered" and q["by"] == [claim["id"]]:
                    q["extract"] = node["id"]
    return nodes


def apply_changes(state, changes, expected_revision):
    """Fold a locally validated delta. Never mutate a committed snapshot in place."""
    if (state["task_id"] != changes["task_id"] or state["revision"] != expected_revision
            or changes["revision"] != expected_revision + 1):
        raise EvidenceError("stale_revision", "任务版本已变化。")
    result = deepcopy(state)
    result["revision"] += 1
    for q in changes.get("questions", ()):
        key = q["question_id"]
        saved = deepcopy(q)
        if key in result["questions"] and result["questions"][key]["anchors"] != q["anchors"]:
            original = result["questions"][key]["anchors"]
            # A redacted view may send a strict subspan. Keep the stable
            # original locally so later views are always projected afresh.
            if not q.get("projected") or not q["anchors"] or not all(
                    any(_subspan(anchor, old) for old in original) for anchor in q["anchors"]):
                raise EvidenceError("stale_reference", "不能覆盖原问题的出处。")
            saved["anchors"] = original
        result["questions"][key] = saved
    for qid in changes.get("withdrawn", ()):
        if qid not in result["questions"]:
            raise EvidenceError("stale_reference", "待撤回问题不存在。")
        result["questions"].pop(qid)

    facts, nodes = result["facts"], result["nodes"]
    invalidated = set()
    if changes.get("correction"):
        target = changes["correction"]
        for key, row in {**nodes, **facts}.items():
            if any(intersects(target, r) for r in row.get("refs", ())):
                invalidated.add(key)
                if key in facts:
                    facts[key]["validity"] = "superseded"
    for node in changes.get("nodes", ()):
        if node["id"] in nodes or node["task_id"] != result["task_id"]:
            raise EvidenceError("invalid_dependency", "重复或跨任务的依赖。")
        nodes[node["id"]] = deepcopy(node)
    for change in changes.get("fact_changes", ()):
        op = change["op"]
        if op not in ("add", "replace", "suspend", "withdraw"):
            raise EvidenceError("invalid_argument", "未知的事实操作。")
        old = None
        if op != "add":
            old = facts.get(change.get("fact"))
            if old is None or old["validity"] == "superseded":
                raise EvidenceError("stale_reference", "原条件不可用。")
            invalidated.add(old["fact_id"])
            old["validity"] = "pending" if op == "suspend" else "superseded"
        if op in ("add", "replace"):
            new = deepcopy(change["new"])
            key = new["fact_id"]
            if key in nodes or not new["refs"] or new["validity"] not in ("active", "pending", "disputed"):
                raise EvidenceError("invalid_argument", "事实重复或缺少依据。")
            if old:
                if not _same_field(old, new):
                    raise EvidenceError("wrong_applicability", "不能用不同对象或属性的记录替换原条件。")
                if old["role"] == "observation" and not change.get("confirmed_later"):
                    # Upload order alone cannot resolve two incompatible observations.
                    old["validity"] = new["validity"] = "disputed"
                else:
                    new["supersedes"] = old["fact_id"]
            facts[key] = new
            nodes[key] = {"depends_on": list(new.get("depends_on", ()))}
    updated = {q["question_id"] for q in changes.get("questions", ())}
    for key in affected_by(nodes, invalidated):
        nodes[key]["stale"] = True
        for qid in nodes[key].get("questions", ()):
            if qid in result["questions"] and qid not in updated:
                result["questions"][qid]["state"] = "open"
    return result


def rebuild(turns, task_id):
    state = empty(task_id)
    for turn in turns:
        if turn["task_id"] == task_id:
            delta = turn["result"]["state"]["task_delta"]
            state = apply_changes(state, delta, state["revision"])
    return state


def _subspan(anchor, old):
    delta = anchor["offset"] - old["offset"]
    return (all(anchor[k] == old[k] for k in ("source_id", "version", "turn_id"))
            and delta >= 0 and old["quote"].startswith(anchor["quote"], delta))


def _visible_question(anchors, selection):
    """Preserve the question outside a masked choice, never reveal the old value."""
    parts = []
    for ref in anchors:
        row = selection.get((ref["source_id"], ref["version"]))
        if not row or row["kind"] != "user":
            return []
        start = ref["offset"]
        visible = row["content"][start:start + len(ref["quote"])]
        for match in re.finditer(r"[^█]+", visible):
            phrase = match[0].strip()
            if phrase and any(ch.isalnum() for ch in phrase):
                part = {**ref, "offset": start + match.start() + match[0].index(phrase), "quote": phrase}
                if not _subspan(part, ref):
                    return []
                parts.append(part)
    return parts if len(parts) <= 10 else []


def project(state, selection, *, preserve_questions=False):
    """Only selected sources may support an input. Never import prior model prose."""
    def visible(ref):
        item = selection.get((ref["source_id"], ref["version"]))
        if not item:
            return False
        if "offset" in ref:
            return item["content"].startswith(ref["quote"], ref["offset"])
        return item["kind"] == "image" and bool(ref.get("region"))

    def allowed(refs):
        return refs and all(map(visible, refs))

    questions, facts = [], []
    for q in state["questions"].values():
        anchors = q["anchors"] if allowed(q["anchors"]) else (
            _visible_question(q["anchors"], selection) if preserve_questions else [])
        if anchors:
            # Reconstruct the prompt from permitted user words, not the previous answer.
            questions.append({"id": f"Q{len(questions)+1}", "question_id": q["question_id"],
                              "intent": " / ".join(a["quote"] for a in anchors),
                              "anchors": deepcopy(anchors)})
            if anchors != q["anchors"]:
                questions[-1]["projected"] = True
            node = state["nodes"].get(q.get("extract"))
            if node and q["state"] == "answered" and not node.get("stale") and allowed(node["refs"]):
                questions[-1]["extract"] = deepcopy(node["refs"][0])
    for key, fact in state["facts"].items():
        if (preserve_questions and fact.get("question_id") and
                not any(q["question_id"] == fact["question_id"] for q in questions)):
            continue
        if (fact["validity"] == "active" and not state["nodes"][key].get("stale")
                and allowed(fact["refs"]) and all(map(visible, fact.get("dependencies", ())))):
            facts.append({**deepcopy(fact), "id": f"F{len(facts)+1}"})
    return {"questions": questions, "facts": facts}
