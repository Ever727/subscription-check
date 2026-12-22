"""Versioned offline traces through the local service and the provider adapter.

Only the in-tree fixture is executable. Replays re-run that exact script,
never arbitrary data or instructions supplied in a recorded file.
"""
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from agent.demo import reply
from agent.diagnostics import TASK_CONTRACT, TASK_TRACE_VERSION
from storage.service import Service
from .scenarios import FakeClock, ScriptedTransport, TraceError, task_branches
from .trace import PRIVATE, encoded


def _plan():
    return {"contract_version": TASK_CONTRACT, "trace_version": TASK_TRACE_VERSION,
            "recording": "scripted_service", "approval_channel": "none", "web": False,
            "branches": task_branches()}


def _checked(text):
    if PRIVATE.search(text):
        raise TraceError("private_data")
    return text


def _finish(service, token):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        job = service.jobs.read(token)
        if job["status"] == "complete":
            return job["result"]
        if job["status"] != "running":
            break
        sleep(.005)
    service.jobs.cancel(token)
    raise TraceError("service_incomplete")


def _observe(service, session, wire, spec, branch, number):
    before = len(wire.sent)
    data = b64encode(spec["material"].encode()).decode()
    preview = service.preview({"id": session["id"], "revision": session["revision"],
                               "attachments": [{"name": "test.txt", "data": data}],
                               **{k: spec[k] for k in ("message", "mode", "history_selection")}})
    if (preview.get("contract_version") != TASK_CONTRACT or not preview["controlled"]
            or preview["scope"]["web"] or len(wire.sent) != before):
        raise TraceError("invalid_preview")
    start = {k: preview[k] for k in ("id", "revision", "preview_id")}
    updated = _finish(service, service.start({**start, "consent": True})["job_id"])
    result = updated["turns"][-1]["result"]
    usage, telemetry = result["usage"], result["telemetry"]
    sent = wire.sent[before:]
    if (result.get("contract_version") != TASK_CONTRACT or telemetry["contract"] != TASK_CONTRACT
            or telemetry["version"] != TASK_TRACE_VERSION or telemetry["http_sent"] != 0
            or usage["calls"] != len(sent) or usage["usage_missing"]
            or usage["web"] != dict(search=0, read=0, http=0)):
        raise TraceError("invalid_execution")
    # Map volatile local identities to task-relative turn and question locations.
    # No session IDs, request bodies, hidden reasoning or previews are serialized.
    questions = [{k: q[k] for k in ("id", "intent", "state", "by")} for q in result["questions"]]
    claims = [{**{k: c[k] for k in ("id", "verdict", "targets", "text")},
               "refs": [{k: ref[k] for k in ("turn_id", "version", "offset", "quote")}
                        for ref in c["evidence"]]} for c in result["claims"]]
    row = {"schema_version": TASK_TRACE_VERSION, "contract_version": TASK_CONTRACT,
           "case": branch, "turn": number, "revision": updated["revision"],
           "task_revision": result["state"]["task_delta"]["revision"],
           "mode": preview["mode"], "history": [t["number"] for t in preview["history"]],
           "tools": telemetry["tools"], "stages": telemetry["stages"], "issues": result["issues"],
           "questions": questions, "claims": claims, "answer": result["answer"],
           "review_status": result["review_status"], "status": result["status"],
           "calls": len(sent), "tokens": usage["total_tokens"]}
    states = [q["state"] for q in questions]
    if number == 1:
        expected, origins = ["answered", "waiting"], [1]
    elif branch == "supplement":
        expected, origins = ["answered", "answered"], [1, 2]
    else:
        expected, origins = ["answered"], [2]
    turns = updated["turns"]
    origin_ids = {q["question_id"] for q in turns[0]["result"]["questions"]}
    current_ids = {q["question_id"] for q in result["questions"]}
    switch = spec["mode"] == "switch"
    checks = {
        "states": states == expected and len(result["gaps"]) == (1 if number == 1 else 0),
        "history": row["history"] == spec["history_selection"] and row["mode"] == spec["mode"],
        "scope": ((turns[0]["task_id"] != turns[-1]["task_id"]) == switch
                  and row["task_revision"] == (1 if switch else number)),
        "identity": (len(current_ids) == len(questions) and
                     (current_ids.isdisjoint(origin_ids) if switch else current_ids == origin_ids)),
        "proposed": (row["stages"].get("preflight") == 1
                     and row["tools"].get("submit_answer", {}).get("last") == "ok"),
        "review": result["review_complete"] and len(sent) == 2 and bool(sent[0].get("tools"))
                  and not sent[-1].get("tools"),
        "sources": (len(claims) == len(origins) and all(
            c["verdict"] == "SUPPORTED" and c["text"] in row["answer"] and
            len(c["refs"]) == 1 and c["refs"][0]["turn_id"] == n and
            c["text"] == c["refs"][0]["quote"] == turns[n-1]["materials"][0]["content"]
            for c, n in zip(claims, origins))),
        "stable_refs": all(ref["source_id"] == turns[ref["turn_id"]-1]["materials"][0]["source_id"]
                           for claim in result["claims"] for ref in claim["evidence"]),
    }
    if number > 1:
        original = turns[0]["materials"][0]["content"]
        checks["transport_scope"] = all(
            all((value in encoded(req)) == bool(row["history"]) for value in (original, turns[0]["message"]))
            for req in sent)
    row.update(checks=checks, passed=all(checks.values()))
    return updated, row


def _exercise():
    rows = []
    for branch, turns in task_branches().items():
        steps = [step for turn in turns for step in
                 (reply(tool="submit_answer", args=turn["proposal"]), reply(turn["review"]))]
        wire = ScriptedTransport(*steps)
        with TemporaryDirectory() as root:
            service = Service(Path(root), v25=True, client_factory=wire.client_factory, clock=FakeClock())
            session = service.new()
            for number, spec in enumerate(turns, 1):
                session, row = _observe(service, session, wire, spec, branch, number)
                rows.append(row)
                if not row["passed"]:
                    break
    return rows


def _report(rows):
    return {"mode": "offline-v25", "external_calls": 0, "scripted_calls": sum(r["calls"] for r in rows),
            "completion": [sum(r["passed"] for r in rows), sum(map(len, task_branches().values()))],
            "turns": [{"case": r["case"], "turn": r["turn"], "checks": r["checks"]} for r in rows],
            "trace_sha256": sha256(encoded(rows).encode()).hexdigest()}


def record(folder):
    rows = _exercise()
    report = _report(rows)
    texts = {"plan.json": _checked(encoded(_plan())), "report.json": _checked(encoded(report)),
             "trace.jsonl": _checked("\n".join(map(encoded, rows)))}
    folder.mkdir(parents=True, exist_ok=False)
    for file, text in texts.items():
        (folder / file).write_text(text + "\n", encoding="utf-8")
    done, total = report["completion"]
    print(f"V2.5 本机脚本验收 {done}/{total} 轮。外部调用 0 次。", folder / "trace.jsonl")
    return 0 if done == total else 1


def compare(path, plan, report):
    if encoded(plan) != encoded(_plan()):
        raise TraceError("incompatible_manifest")
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    _checked(encoded(rows))
    if not rows or any(r["schema_version"] != TASK_TRACE_VERSION or r["contract_version"] != TASK_CONTRACT
                       for r in rows) or encoded(report) != encoded(_report(rows)):
        raise TraceError("invalid_task_trace")
    current = _exercise()
    if len(rows) != len(current):
        raise TraceError("incomplete_trace")
    return {"external_calls": 0, "source_contract": TASK_CONTRACT, "runtime_contract": TASK_CONTRACT,
            "cases": [{"case": new["case"], "turn": new["turn"], "matched": encoded(old) == encoded(new),
                       "passed": new["passed"]} for old, new in zip(rows, current)]}
