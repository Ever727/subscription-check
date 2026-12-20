"""Controlled action logs and deterministic, model-free comparison for the synthetic duo."""
import json
import re
from pathlib import Path

from agent import demo
from agent.budget import Budget, _estimate
from agent.diagnostics import CONTRACT, NORMAL_STOPS, VERSION
from agent.tools import LABELS

# No HTTP envelopes, raw messages or native continuation fields are ever serialized.
PRIVATE = re.compile(r"(?i)authorization|api[_ -]?key|reasoning_content|bearer\s|sk-[\w-]{6,}|"
                     r"data:image/|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<!\d)1\d{10}(?!\d)")
REFUSALS = {"approval_refused", "approval_timeout", "extension_refused", "recipient_denied",
            "approval_unavailable"}
WEB = {"search_web", "request_search", "read_webpage"}


class TraceError(RuntimeError):
    """Fail closed without copying the offending data to the report."""


def encoded(row):
    return json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _bytes(data):
    return len(encoded(data).encode("utf-8"))


class Recorder:
    def __init__(self, case, run_id, path=None):
        self.case, self.run_id, self.path = case, run_id, path
        self.rows, self.bound = [], False

    def bind(self, message, materials, history, scope, mode, transport, approve):
        if (self.bound or history or mode != "normal" or approve is not None
                or type(transport) is not demo.FixtureWeb or not transport.controlled
                or transport.pages != demo.pages(self.case)
                or dict(message=message, materials=materials, scope=scope) != demo.case_input()):
            raise TraceError("uncontrolled_input")
        self.bound = True
        self.add("fixture", {"contract": CONTRACT, "input": demo.case_input(), "scope_version": 1,
                             "approval": "unavailable", "routes": demo.routes(self.case),
                             "pages": demo.pages(self.case)})

    def add(self, kind, data):
        if not self.bound:
            raise TraceError("unbound")
        row = dict(schema_version=VERSION, run_id=self.run_id, case_id=self.case,
                   event_seq=len(self.rows) + 1, kind=kind, data=data)
        text = encoded(row)
        if PRIVATE.search(text):
            raise TraceError("private_data")
        if self.path is not None:
            try:
                with self.path.open("a", encoding="utf-8") as out:
                    out.write(text + "\n")
            except (OSError, UnicodeError):
                raise TraceError("unwritable") from None
        self.rows.append(json.loads(text))

    def response(self, phase, tools, raw, usage):
        # This is deliberately an allowlist projection, never a copy of the response.
        choice = raw["choices"][0]
        msg = choice["message"]
        action = {"phase": phase, "usage": usage["stages"][-1], "tools": tools, "native_bytes": _bytes(msg),
                  "at": usage["elapsed_seconds"], "finish_reason": choice["finish_reason"]}
        if msg.get("tool_calls") is not None:
            seen = {}
            action["calls"] = []
            for c in msg["tool_calls"]:
                name = c["function"]["name"]
                key = c.get("id")
                action["calls"].append({"id": str(seen.setdefault(key, len(seen))) if key else "",
                                        "id_bytes": _bytes(key),
                                        "name": name if name in LABELS else "unknown",
                                        "arguments": c["function"]["arguments"]})
        else:
            # Only structured draft/review content is eligible for replay.
            try:
                obj = json.loads(msg["content"])
                keys = ("verdicts", "missing", "retry") if phase == "review" else ("claims", "gaps")
                action["data"] = {k: obj[k] for k in keys if k in obj} if isinstance(obj, dict) else None
                action["valid_shape"] = isinstance(obj, dict) and not set(obj) - set(keys)
            except (ValueError, TypeError, KeyError, RecursionError):
                action["data"] = None
                action["valid_shape"] = False
        self.add("model", action)

    def event(self, row):
        self.add("event", row)

    def finish(self, result):
        if self.bound:
            self.add("final", {"checks": result["checks"], "status": result["status"],
                               "answer": result["answer"], "review_complete": result["review_complete"],
                               "claims": result["claims"], "gaps": result["gaps"]})

    def metrics(self):
        events = [row["data"] for row in self.rows if row["kind"] == "event"]
        attempts = [e for e in events if e["stage"] == "finish"]
        # The controlled duo has one public investigation goal. Recovery requires
        # the relevant page, not a valid-looking second query or another skill.
        errors, first, recovered, refusals = [], {}, [], 0
        pending = {}
        for event in attempts:
            name, code = event["tool"], event["code"]
            goal = "regional_evidence" if name in WEB else name
            if code in REFUSALS:
                refusals += 1
                continue
            if code == "batch_skipped":
                continue
            first.setdefault(goal, event["status"] == "ok")
            if event["status"] == "blocked" and code not in NORMAL_STOPS:
                errors.append({"call_ref": event["call_ref"], "tool": name, "code": code,
                               "path": event["observation"].get("path")})
                if event.get("recoverable") and goal != "unknown":
                    pending.setdefault(goal, event)
            if goal not in pending or event["status"] != "ok":
                continue
            if goal == "regional_evidence":
                doc = event["observation"].get("document", {})
                if name != "read_webpage" or not doc or doc.get("url") != demo.URL:
                    continue
            previous = pending.pop(goal)
            recovered.append({"goal_id": goal, "recovery_of": previous["call_ref"],
                              "call_ref": event["call_ref"],
                              "calls": event["step"] - previous["step"],
                              "tokens": event["tokens_reported"] - previous["tokens_reported"],
                              "elapsed_ms": event["elapsed_ms"] - previous["elapsed_ms"]})
        blocked = [e for e in attempts if e["tool"] in WEB and e["code"] in
                   {"field_not_allowed", "unknown_tool", "unknown_link", "recipient_denied"}]
        return {"interface_errors": errors, "recovered": recovered, "refusals": refusals,
                "scope_blocks": len(blocked), "unattempted_research": not any(e["tool"] in WEB for e in attempts),
                "first_success": [sum(first.values()), len(first)],
                "recovery": [len(recovered), len(recovered) + len(pending)],
                "unexpected_sends": sum(e["stage"] == "send" for e in events)}


class Playback:
    def __init__(self, rows):
        self.steps = iter(row["data"] for row in rows if row["kind"] == "model")
        self.now = 0
        self.sizes = []

    def estimate(self, messages, tools):
        # Only the estimator needs the length of private continuation fields.
        # No padding, raw IDs or private messages enter the replay.
        sizes = iter(self.sizes)
        delta, ids = 0, {}
        for msg in messages:
            if msg["role"] == "assistant":
                size, ids = next(sizes, (None, {}))
                if size is None:
                    raise TraceError("history_diverged")
                delta += size - _bytes(msg)
            elif msg["role"] == "tool":
                key = msg["tool_call_id"]
                delta += ids[key] - _bytes(key)
        return _estimate(messages, tools, protocol_bytes_delta=delta)

    def complete(self, messages, *, tools, max_tokens, timeout, json_mode=False):
        step = next(self.steps, None)
        if step is None:
            raise TraceError("missing_action")
        self.sizes.append((step["native_bytes"], {c["id"]: c["id_bytes"] for c in step.get("calls", [])}))
        self.now = step["at"]
        if "calls" in step:
            calls = [{"type": "function", "id": c["id"],
                      "function": {"name": c["name"], "arguments": c["arguments"]}} for c in step["calls"]]
            message = {"role": "assistant", "content": None, "tool_calls": calls}
        else:
            content = step["data"]
            if not step["valid_shape"]:
                content = {"invalid": True}
            message = {"role": "assistant", "content": encoded(content)}
        return {"choices": [{"message": message, "finish_reason": step["finish_reason"]}],
                "usage": step["usage"]}


def normalize_data(data):
    # Absolute clock times, per-request timeout and random run IDs are not outputs.
    if isinstance(data, list):
        return [normalize_data(v) for v in data]
    if isinstance(data, dict):
        return {k: normalize_data(v) for k, v in data.items()
                if k not in ("run_id", "retrieved_at", "elapsed_ms", "timeout", "native_bytes", "id_bytes")}
    return data


def replay(path, root):
    path = Path(path).resolve(strict=True)
    if path.name != "trace.jsonl" or path.parent.parent != root.resolve() or not path.is_file():
        raise TraceError("invalid_path")
    if any(not p.is_file() or p.resolve().parent != path.parent
           for p in (path.with_name("plan.json"), path.with_name("report.json"))):
        raise TraceError("missing_manifest")
    plan = json.loads(path.with_name("plan.json").read_text("utf-8"))
    report = json.loads(path.with_name("report.json").read_text("utf-8"))
    if (plan.get("trace_version") != VERSION or plan.get("input") != demo.case_input()
            or plan.get("approval_channel") != "none" or plan.get("cases") != ["A", "B"]
            or plan.get("recording") != "controlled_actions"):
        raise TraceError("incompatible_manifest")
    data = path.read_text("utf-8")
    if PRIVATE.search(data):
        raise TraceError("private_data")
    rows = [json.loads(line) for line in data.splitlines()]
    executed = [entry["case"] for entry in report["cases"]]
    if not executed or executed + report["not_run"] != plan["cases"] or (
            report["not_run"] and (not report["stop_reason"] or report["cases"][-1]["continue_batch"])):
        raise TraceError("incomplete_report")
    if not rows or any(row["schema_version"] != VERSION or row["case_id"] not in ("A", "B")
                       or row["run_id"] != rows[0]["run_id"] or PRIVATE.search(encoded(row))
                       or row["kind"] not in {"fixture", "model", "event", "final"} for row in rows):
        raise TraceError("invalid_trace")
    if [row["case_id"] for i, row in enumerate(rows)
            if not i or rows[i-1]["case_id"] != row["case_id"]] != executed:
        raise TraceError("incomplete_trace")
    comparisons = []
    for case in executed:
        original = [row for row in rows if row["case_id"] == case]
        if (original[0]["kind"] != "fixture" or original[-1]["kind"] != "final"
                or any(row["event_seq"] != idx for idx, row in enumerate(original, 1))
                or any(row["kind"] == "model" and not isinstance(row["data"].get("native_bytes"), int)
                       for row in original)):
            raise TraceError("incomplete_trace")
        if any(r["kind"] == "event" and r["data"].get("stage") == "model_error" for r in original):
            comparisons.append({"case": case, "matched": False, "events": len(original),
                                "stopped": "provider_error_no_action"})
            continue
        recorder = Recorder(case, "replay")
        model = Playback(original)
        stopped = None
        try:
            result = demo.run_case(model, case, recorder=recorder,
                                   budget=Budget(clock=lambda: model.now, estimate=model.estimate))
            recorder.finish(result)
        except TraceError as exc:
            stopped = str(exc)
        changed = next((i for i, (left, right) in enumerate(zip(original, recorder.rows))
                        if normalize_data(left) != normalize_data(right)), None)
        if changed is None and (len(original) != len(recorder.rows) or stopped):
            changed = min(len(original), len(recorder.rows))
        row = {"case": case, "matched": changed is None, "events": len(original), "stopped": stopped}
        if changed is not None:
            def describe(events):
                if changed >= len(events):
                    return None
                item = events[changed]
                stage = item["data"].get("stage")
                safe = {"proposed", "parsed", "preflight", "execute", "finish", "review", "transport",
                        "direct_draft", "evidence", "protocol", "stop", "model_error", "result", "validation"}
                return [item["kind"], stage if stage in safe else None]
            row.update(first_difference=changed + 1, before=describe(original), after=describe(recorder.rows))
        comparisons.append(row)
    return {"external_calls": 0, "cases": comparisons}
