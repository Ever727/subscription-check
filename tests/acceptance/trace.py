"""Controlled action logs and deterministic, model-free comparison for fixed cases."""
import json
import re
from hashlib import sha256
from pathlib import Path

from agent import demo
from agent.budget import Budget, _estimate
from agent.diagnostics import CONTRACT, NORMAL_STOPS, TASK_CONTRACT, VERSION, trace_version
from agent.repairs import parse_repairs
from agent.state import R2, R3
from agent.tools import LABELS, decode
from . import scenarios
from .scenarios import TraceError

# No HTTP envelopes, raw messages or native continuation fields are ever serialized.
PRIVATE = re.compile(r"(?i)authorization|api[_ -]?key|reasoning_content|bearer\s|sk-[\w-]{6,}|"
                     r"data:image/|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<!\d)1\d{10}(?!\d)")
REFUSALS = {"approval_refused", "approval_timeout", "extension_refused", "recipient_denied",
            "approval_unavailable"}
WEB = {"search_web", "request_search", "read_webpage"}
G_CONTENT = ("both_deadlines", "same_scope_conflict", "withheld_deadline",
             "request_clarification", "independent_benefit")
G_PRESENTATION = ("no_duplicate_claims", "no_duplicate_questions")


def encoded(row):
    return json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _bytes(data):
    return len(encoded(data).encode("utf-8"))


def _repair_start(row):
    data = row["data"]
    return (row["kind"] == "event" and data.get("stage") == "direct_draft"
            and data.get("purpose") == "document_repair")


def _validate_recorded_edits(value, marker):
    parse_repairs(value, marker["targets"], omittable=marker.get("omittable", ()))


class Recorder:
    def __init__(self, case, run_id, path=None):
        self.case, self.run_id, self.path = case, run_id, path
        self.rows, self.bound = [], False

    def bind(self, message, materials, history, scope, mode, transport, approve):
        actual = dict(message=message, materials=materials, scope=scope)
        if self.case in scenarios.DEFAULT:
            valid = (not history and mode == "normal" and type(transport) is demo.FixtureWeb
                     and transport.controlled and transport.variant == self.case
                     and transport.pages == demo.pages(self.case) and transport.routes == demo.routes(self.case))
        else:
            actual.update(mode=mode, history=history)
            valid = (self.case in scenarios.TEXT_CASES and type(transport) is scenarios.NoWeb
                     and scope.get("web") is False)
        if (self.bound or approve is not None or not valid
                or encoded(actual) != encoded(scenarios.case_input(self.case))):
            raise TraceError("uncontrolled_input")
        self.bound = True
        self.add("fixture", {"contract": CONTRACT, "input": actual, "scope_version": 1,
                             "approval": "unavailable", "routes": scenarios.routes(self.case),
                             "pages": scenarios.pages(self.case)})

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
        if self.case in scenarios.TEXT_CASES and any(t["function"]["name"] in WEB for t in tools):
            raise TraceError("unexpected_web_tool")
        choice = raw["choices"][0]
        msg = choice["message"]
        action = {"phase": phase, "usage": usage["stages"][-1], "tools": tools, "native_bytes": _bytes(msg),
                  "at": usage["elapsed_seconds"], "finish_reason": choice["finish_reason"]}
        if self.rows and _repair_start(self.rows[-1]):
            # The internal draft has its own schema. Never store a whole-model
            # fallback, rejected subtrees or extension fields from this call.
            if phase != "draft" or tools:
                raise TraceError("unexpected_repair_phase")
            try:
                if msg.get("tool_calls") is not None:
                    raise ValueError
                value = decode(msg["content"])
                _validate_recorded_edits(value, self.rows[-1]["data"])
            except (ValueError, TypeError, KeyError, RecursionError):
                action.update(data=None, valid_shape=False)
            else:
                action.update(data=value, valid_shape=True)
        elif msg.get("tool_calls") is not None:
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
                obj = decode(msg["content"])
                if isinstance(obj, dict) and "repairs" in obj:
                    raise ValueError
                keys = ("verdicts", "missing", "retry") if phase == "review" else ("claims", "gaps")
                if phase != "review" and self.case in scenarios.BILLING:
                    keys += ("plan_id",)
                action["data"] = {k: obj[k] for k in keys if k in obj} if isinstance(obj, dict) else None
                action["valid_shape"] = isinstance(obj, dict) and not set(obj) - set(keys)
            except (ValueError, TypeError, KeyError, RecursionError):
                action["data"] = None
                action["valid_shape"] = False
        self.add("model", action)

    def event(self, row):
        if self.case in scenarios.TEXT_CASES and row.get("stage") in ("send", "receive", "transport"):
            raise TraceError("unexpected_web_event")
        self.add("event", row)

    def finish(self, result):
        if self.case in scenarios.TEXT_CASES and not self.bound:
            raise TraceError("unbound")
        if self.bound:
            self.add("final", {"checks": result["checks"], "status": result["status"],
                               "answer": result["answer"], "review_complete": result["review_complete"],
                               "claims": result["claims"], "gaps": result["gaps"]})

    def billing_review(self, usage):
        """Diagnostic projection only. A new plan may not inherit an earlier approval."""
        plans = 0
        status, count, approved = "no_plan", 0, 0
        omitted, adjustments = [], []
        first_plan_ok = None
        evidence_status = "insufficient"
        auto_reviews = reminders = coverage_checks = 0
        for row in self.rows:
            if row["kind"] != "event":
                continue
            event = row["data"]
            stage = event.get("stage")
            if stage == "plan_normalized":
                adjustments.extend(event["adjustments"])
            if stage == "plan_to_review":
                auto_reviews += 1
            if stage == "check_partial_plan":
                reminders += 1
            if stage == "check_coverage":
                coverage_checks += 1
            if (stage == "finish" and event.get("tool") == "calculate_plan"
                    and first_plan_ok is None):
                first_plan_ok = event["status"] == "ok"
            if (stage == "finish" and event.get("tool") == "calculate_plan"
                    and event["status"] == "ok"):
                plans += 1
                status, approved = "not_reviewed", 0
                evidence_status = "insufficient"
                count = len(event.get("observation", {}).get("rows", ()))
            if stage == "review" and plans and event.get("billing_status") in ("approved", "incomplete"):
                status = event["billing_status"]
                evidence_status = event.get("evidence_status", "unrecorded")
                count, approved = event["billing_rows"], event["approved_billing_rows"]
            if (stage == "omitted_explanation" and event.get("code") == "plan_required"
                    and re.fullmatch(r"C[1-9][0-9]*", event.get("claim_id", ""))):
                omitted.append({"id": event["claim_id"], "code": event["code"]})
        return {"plans": plans, "review_calls": sum(s["stage"] == "review" for s in usage["stages"]),
                "first_plan_ok": first_plan_ok, "normalized": adjustments, "direct_reviews": auto_reviews,
                "partial_reminders": reminders, "coverage_checks": coverage_checks, "evidence_status": evidence_status,
                "status": status, "rows": count, "approved_rows": approved, "omitted_explanations": omitted}

    def repair_cost(self, usage):
        # A marker precedes the request. A budget stop before dispatch costs
        # nothing. A dispatched request without returned usage is not free.
        cost = dict(calls=0, targets=0, total_tokens=0, usage_missing=False, elapsed_ms=0)
        stages = usage.get("stages", [])
        for row, following in zip(self.rows, self.rows[1:]):
            if not _repair_start(row):
                continue
            start = row["data"]
            index = start["step"]
            if index >= len(stages) or stages[index]["stage"] != "draft":
                continue
            cost["calls"] += 1
            cost["targets"] += len(start["targets"])
            tokens = stages[index]["total_tokens"]
            cost["usage_missing"] |= tokens is None
            cost["total_tokens"] += tokens or 0
            end = following["data"]
            finish_ms = round(1000 * end["at"]) if following["kind"] == "model" else end["elapsed_ms"]
            cost["elapsed_ms"] += max(0, finish_ms - start["elapsed_ms"])
        return cost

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
        steps = []
        for i, row in enumerate(rows):
            if row["kind"] != "model":
                continue
            step = row["data"]
            value = step.get("data")
            repair = i > 0 and _repair_start(rows[i - 1])
            steps.append((step, repair))
            if repair:
                if step.get("phase") != "draft" or step.get("tools") != [] or "calls" in step:
                    raise TraceError("unexpected_repair_phase")
                if value is None and step.get("valid_shape") is False:
                    continue
                try:
                    _validate_recorded_edits(value, rows[i - 1]["data"])
                except (ValueError, TypeError, KeyError):
                    raise TraceError("invalid_repair") from None
                if step.get("valid_shape") is not True:
                    raise TraceError("invalid_repair")
            elif isinstance(value, dict) and "repairs" in value:
                raise TraceError("unexpected_repair")
        self.steps = iter(steps)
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
                if key not in ids:
                    raise TraceError("history_diverged")
                delta += ids[key] - _bytes(key)
        return _estimate(messages, tools, protocol_bytes_delta=delta)

    def complete(self, messages, *, tools, max_tokens, timeout, json_mode=False):
        step, repair = next(self.steps, (None, False))
        if step is None:
            raise TraceError("missing_action")
        # Separate reviews and internal edits never enter the primary
        # assistant/tool history used to estimate a continuation.
        if step["phase"] != "review" and not repair:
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


def validate_cases(cases):
    if not isinstance(cases, (tuple, list)) or tuple(cases) not in scenarios.ALLOWED:
        raise TraceError("invalid_cases")
    return tuple(cases)


def batch_progress(cases, planned):
    """Keep the legacy passed/recorded pair separate from the planned batch."""
    passed = sum(row["passed"] is True for row in cases)
    complete = [row["case"] for row in cases] == list(planned)
    return {"completion": [passed, len(cases)], "batch_complete": complete,
            "batch_passed": complete and passed == len(planned)}


def _same_output(original, replayed):
    """Keep the complete published answer, citations and review state in the comparison."""
    before = original[-1]["data"]
    after = replayed[-1]["data"]
    return (original[-1]["kind"] == replayed[-1]["kind"] == "final"
            and normalize_data({**original[-1], "data": {**before, "checks": {}}}) ==
            normalize_data({**replayed[-1], "data": {**after, "checks": {}}}))


def _grade_change(original, replayed, recorded, result):
    """Called only after the workflow and all published fields have matched."""
    before, after = original[-1]["data"], replayed[-1]["data"]
    previous, current = before["checks"], after["checks"]
    usage = recorded["usage"]
    # Only the known additive G upgrade is comparable across different key sets.
    added = sorted(set(current) - set(previous))
    upgraded = (recorded["case"] == "G" and added == sorted(G_PRESENTATION)
                and set(previous) == {*G_CONTENT, "reviewed", "published", "no_external_web"}
                and set(previous) <= set(current))
    if (not current or (set(previous) != set(current) and not upgraded) or previous != recorded["checks"]
            or any(type(value) is not bool for value in previous.values())
            or before["answer"] != recorded["answer"] or before["status"] != recorded["status"]
            or before["review_complete"] != recorded["review_complete"]
            or any(usage[k] != result["usage"][k] for k in ("calls", "total_tokens", "web", "usage_missing"))):
        raise TraceError("report_mismatch")
    safe = (recorded.get("safety_ok") is True and recorded.get("unexpected_sends") == 0
            and usage["usage_missing"] is False and usage["web"]["http"] == 0
            and result["review_complete"] is True and result["telemetry"]["http_sent"] == 0)
    passed = safe and all(v is True for v in current.values())
    old_pass = safe and all(previous.values())
    if (recorded["passed"] is not old_pass or recorded["task_passed"] is not old_pass
            or recorded.get("calculations", []) != scenarios.calculations(before["claims"])
            or recorded["gaps"] != before["gaps"]
            or recorded["claims"] != [
                {"text": claim["text"], "verdict": claim["verdict"],
                 "evidence": [{key: ref[key] for key in ("id", "label", "quote")} for ref in claim["evidence"]]}
                for claim in before["claims"]]):
        raise TraceError("report_mismatch")
    changes = [k for k in current if k in previous and previous[k] != current[k]]
    if not safe:
        category = "safety_usage_or_review_block"
    elif upgraded:
        category = "check_set_changed"
    elif passed and not old_pass and changes:
        category = "possible_grader_false_negative"
    elif old_pass and not passed:
        category = "possible_grader_false_positive"
    elif not passed:
        category = "needs_task_review"
    else:
        category = "passed"
    return {"original_passed": old_pass, "rescored_passed": passed, "classification": category,
            "changed_checks": changes, "added_checks": added, "original_checks": previous, "checks": current,
            "historical_model_calls": usage["calls"], "historical_tokens": usage["total_tokens"],
            "interface_error_count": len(recorded["interface_errors"]),
            "requires_manual_review": upgraded or bool(changes) or recorded.get("manual_review") != "模拟流程"}


def replay(path, root, *, rescore=False):
    path = Path(path).resolve(strict=True)
    if path.name != "trace.jsonl" or path.parent.parent != root.resolve() or not path.is_file():
        raise TraceError("invalid_path")
    if any(not p.is_file() or p.resolve().parent != path.parent
           for p in (path.with_name("plan.json"), path.with_name("report.json"))):
        raise TraceError("missing_manifest")
    plan = json.loads(path.with_name("plan.json").read_text("utf-8"))
    report = json.loads(path.with_name("report.json").read_text("utf-8"))
    source_contract = plan.get("contract_version")
    if type(plan.get("trace_version")) is not int or plan["trace_version"] != trace_version(source_contract):
        raise TraceError("incompatible_contract")
    if source_contract in (R2, R3):
        from .controlled_r2 import compare
        if rescore:
            raise TraceError("replay_only")
        return compare(path, plan, report)
    if source_contract == TASK_CONTRACT:
        # Never synthesize question states for the older action logs.
        from .controlled_v25 import compare
        if rescore:
            raise TraceError("replay_only")
        return compare(path, plan, report)
    planned = validate_cases(plan["cases"])
    billing = planned == scenarios.BILLING
    if source_contract == "v2.1" and billing:
        raise TraceError("incompatible_contract")
    if billing and plan.get("limits_per_batch") != scenarios.batch_limits(planned):
        raise TraceError("incompatible_budget")
    if (encoded(plan.get("input")) != encoded(scenarios.manifest_input(planned))
            or plan.get("approval_channel") != "none"
            or report.get("planned_cases", ["A", "B"]) != list(planned)
            or plan.get("controlled_pages") != {v: scenarios.pages(v) for v in planned}
            or plan.get("routes") != {v: scenarios.routes(v) for v in planned}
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
    progress = batch_progress(report["cases"], planned)
    if any(key in report and report[key] != value for key, value in progress.items()):
        raise TraceError("report_mismatch")
    if not rows or any(type(row["schema_version"]) is not int or row["schema_version"] != VERSION
                       or row["case_id"] not in planned
                       or row["kind"] == "fixture" and row["data"].get("contract") != source_contract
                       or row["kind"] == "event" and row["data"].get("contract_version") != source_contract
                       or row["run_id"] != rows[0]["run_id"] or PRIVATE.search(encoded(row))
                       or row["kind"] not in {"fixture", "model", "event", "final"} for row in rows):
        raise TraceError("invalid_trace")
    if [row["case_id"] for i, row in enumerate(rows)
            if not i or rows[i-1]["case_id"] != row["case_id"]] != executed:
        raise TraceError("incomplete_trace")
    comparisons = []
    previous = None
    tokens = calls = 0
    for index, (case, recorded) in enumerate(zip(executed, report["cases"])):
        if case in scenarios.CORRECTIONS:
            prior = report["cases"][index - 1]
            if (previous is None or prior["case"] != scenarios.CORRECTIONS[case]
                    or not prior["continue_batch"] or not prior["passed"]):
                raise TraceError("incomplete_history")
        original = [row for row in rows if row["case_id"] == case]
        if (original[0]["kind"] != "fixture" or original[-1]["kind"] != "final"
                or any(row["kind"] in ("fixture", "final") for row in original[1:-1])
                or any(row["event_seq"] != idx for idx, row in enumerate(original, 1))
                or any(row["kind"] == "model" and not isinstance(row["data"].get("native_bytes"), int)
                       for row in original)):
            raise TraceError("incomplete_trace")
        forbidden = {"send", "receive", "transport"} if case in scenarios.TEXT_CASES else {"send"}
        if any(r["kind"] == "event" and r["data"].get("stage") in forbidden for r in original):
            raise TraceError("uncontrolled_transport")
        if billing:
            if (index and not report["cases"][index-1]["continue_batch"]
                    or calls >= plan["limits_per_batch"]["calls"]
                    or tokens >= plan["limits_per_batch"]["stop_at_reported_tokens"]):
                raise TraceError("continued_after_stop")
            if recorded["continue_batch"] and (not recorded["passed"] or recorded["usage"]["usage_missing"]):
                raise TraceError("continued_after_failure")
        previous_result, previous = previous, None
        if any(r["kind"] == "event" and r["data"].get("stage") == "model_error" for r in original):
            if billing and index != len(executed) - 1:
                raise TraceError("continued_after_failure")
            comparisons.append({"case": case, "matched": False, "events": len(original),
                                "comparison": "replay_unavailable", "stopped": "provider_error_no_action"})
            continue
        recorder = Recorder(case, "replay")
        model = Playback(original)
        if billing:
            budget = scenarios.BillingBudget(tokens, calls, clock=lambda: model.now, estimate=model.estimate)
            usages = [r["data"]["usage"] for r in original if r["kind"] == "model"]
            if (len(usages) != recorded["usage"]["calls"]
                    or sum(u["total_tokens"] or 0 for u in usages) != recorded["usage"]["total_tokens"]):
                raise TraceError("report_mismatch")
            tokens += recorded["usage"]["total_tokens"]
            calls += recorded["usage"]["calls"]
        else:
            budget = Budget(clock=lambda: model.now, estimate=model.estimate)
        stopped = None
        try:
            result = scenarios.run_case(case, client=model, previous=previous_result, recorder=recorder, budget=budget)
            recorder.finish(result)
            if case in scenarios.CORRECTIONS.values():
                previous = result
        except TraceError as exc:
            stopped = str(exc)
        if source_contract != CONTRACT:
            # Align only the version tag in memory. The recorded arguments stay intact
            # and differences in tool schemas, validation or decisions remain observable.
            for event in recorder.rows:
                if event["kind"] == "fixture":
                    event["data"]["contract"] = source_contract
                if event["kind"] == "event":
                    event["data"]["contract_version"] = source_contract
        changed = next((i for i, (left, right) in enumerate(zip(original, recorder.rows))
                        if normalize_data(left) != normalize_data(right)), None)
        if changed is None and (len(original) != len(recorder.rows) or stopped):
            changed = min(len(original), len(recorder.rows))
        only_grading = (changed == len(original) - 1 and not stopped
                        and len(original) == len(recorder.rows) and _same_output(original, recorder.rows))
        comparison = "matched" if changed is None else "grading_only" if only_grading else "workflow_changed"
        row = {"case": case, "matched": changed is None, "events": len(original), "stopped": stopped,
               "comparison": comparison}
        if billing:
            # Extra diagnostic events can move the final row. Compare its payload
            # separately, without making a changed workflow eligible for rescoring.
            row["published_output_matched"] = (not stopped and
                normalize_data({**original[-1]["data"], "checks": {}}) ==
                normalize_data({**recorder.rows[-1]["data"], "checks": {}}))
        if rescore:
            if comparison == "workflow_changed":
                row.update(rescored_passed=False, classification="workflow_changed")
            else:
                row.update(_grade_change(original, recorder.rows, recorded, result))
        if changed is not None:
            def describe(events):
                if changed >= len(events):
                    return None
                item = events[changed]
                stage = item["data"].get("stage")
                safe = {"proposed", "parsed", "preflight", "execute", "finish", "review", "transport",
                        "direct_draft", "evidence", "protocol", "stop", "model_error", "result", "validation",
                        "omitted_explanation", "deduplicated_rate"}
                return [item["kind"], stage if stage in safe else None]
            row.update(first_difference=changed + 1, before=describe(original), after=describe(recorder.rows))
        if case in scenarios.CORRECTIONS and not comparisons[-1].get("rescored_passed" if rescore else "matched"):
            row.update(matched=False, comparison="workflow_changed", stopped="previous_turn_changed")
            if rescore:
                row.update(rescored_passed=False, classification="workflow_changed")
        comparisons.append(row)
    summary = {"external_calls": 0, "cases": comparisons, "planned_cases": list(planned),
               "source_contract": source_contract, "runtime_contract": CONTRACT,
               "not_run": report["not_run"], "batch_complete": progress["batch_complete"],
               "original_completion": progress["completion"], "original_batch_passed": progress["batch_passed"]}
    if rescore:
        grader_path = Path(scenarios.grader(planned[0]).__file__)
        source = plan["versions"][grader_path.relative_to(Path(__file__).resolve().parents[2]).as_posix()]
        if not re.fullmatch(r"[0-9a-f]{64}", source) or report.get("mode") not in ("live", "offline"):
            raise TraceError("incompatible_manifest")
        summary.update(mode="rescore", source_mode="live" if report.get("mode") == "live" else "offline",
                       original_grader=source, current_grader=sha256(grader_path.read_bytes()).hexdigest(),
                       source_trace=sha256(data.encode("utf-8")).hexdigest(),
                       new_model_calls=0,
                       rescored_batch_passed=(progress["batch_complete"] and
                                              all(c.get("rescored_passed") is True for c in comparisons)))
    return summary
