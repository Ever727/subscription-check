"""Service-level R2/R3 regression. A paid batch requires a fresh, content-bound approval.

The service receives a transport constrained to two public, fixed tasks. The
replay path can construct scripted adapters only, never a provider connection.
"""
from base64 import b64encode
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
from secrets import token_hex
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from agent import budget
from agent.diagnostics import trace_version
from agent.state import R2, R3
from agent.tools import decode, WEB
from providers import deepseek
from storage.service import Service

from . import fixtures_r2
from .scenarios import TraceError
from .trace import encoded, PRIVATE


ROOT = Path(__file__).resolve().parents[2]
REVISIONS = {R2: "r2", R3: "r3"}
URL = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-flash"
RUNS = [(case, n) for case in fixtures_r2.cases() for n in (1, 2)]
CAP = 24
_PRIVATE_FIELDS = re.compile(
    r'(?i)"(?:reasoning\w*|analysis|thinking\w*|thoughts?|chain_of_thought|messages|tool_call_id|'
    r'preview_id|task_id|source_id|question_id)"\s*:')
_BATCH_ID = re.compile(r"[a-f0-9]{10}")


def _versions():
    # Explicit roots. No user materials, workspaces, credentials or data dirs.
    files = [ROOT / name for name in (
        "calculator.py", "model_api.py", "model_profiles.py", "materials.py",
        "analysis_jobs.py", "previews.py", "conversations.py", "web_tools.py")]
    for directory in ("agent", "storage", "providers", "tests/acceptance"):
        files.extend((ROOT / directory).rglob("*.py"))
    files.extend((ROOT / "skills").rglob("SKILL.md"))
    return {p.relative_to(ROOT).as_posix(): sha256(p.read_bytes()).hexdigest()
            for p in sorted(files)}


def _digest(data):
    return sha256(encoded(data).encode()).hexdigest()


def _manifest(nonce=None, *, contract=R2):
    live = nonce is not None
    profile = deepseek.create_connection("fixture").profile
    if (profile.endpoint, profile.model, profile.reasoning, profile.max_tokens) != (URL, MODEL, "low", 16000):
        raise ValueError("unexpected_profile")
    if live and not re.fullmatch(r"[0-9a-f]{24}", nonce):
        raise ValueError("invalid_nonce")
    return {
        "contract_version": contract, "trace_version": trace_version(contract),
        "recording": REVISIONS[contract] + "_responses",
        "versions": _versions(), "input": fixtures_r2.cases(), "web": False,
        "model": MODEL, "reasoning_effort": "low", "nonce": nonce,
        "recipient": URL if live else "本机受控测试（不外发）",
        "approval_channel": "single_use_digest" if live else "none",
        "limits_per_turn": {"calls": budget.MAX_CALLS, "seconds": budget.MAX_SECONDS},
        "limits_per_request": {"output_tokens": budget.MAX_OUTPUT, "seconds": budget.REQUEST_SECONDS},
        "limits_per_batch": {"calls": CAP, "stop_at_reported_tokens": budget.MAX_TOKENS},
        "notice": "仅使用清单中的合成材料和选定历史，模型可见工具反馈和审查材料。"
                  "记录受控动作、结构化判定和逐轮结果。未知用量、超时或关键失败停批。"
                  "累计用量是停发线，最后一次可能超过阈值，真实调用按实际账单计费。"
    }


def _write(file, data):
    file.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")


def prepare(output, *, contract=R2):
    plan = _manifest(token_hex(12), contract=contract)
    version = REVISIONS[contract]
    approval = _digest(plan)
    folder = output / (version + "-plan-" + approval)
    folder.mkdir(parents=True, exist_ok=False)
    _write(folder / "plan.json", plan)
    print(json.dumps({k: v for k, v in plan.items() if k != "versions"}, ensure_ascii=False, indent=2))
    print("完整清单和版本", folder / "plan.json")
    print("真实调用 0 次。核对并授权后才可执行一次")
    print(f"python -B -m tests.acceptance live-v25-{version} --approve " + approval)
    return 0


def live(output, approval, credential, *, contract=R2):
    if not re.fullmatch(r"[0-9a-f]{64}", approval):
        raise ValueError("invalid_approval")
    folder = output / (REVISIONS[contract] + "-plan-" + approval)
    path = folder / "plan.json"
    if (folder.resolve().parent != output.resolve() or path.resolve(strict=True).parent != folder.resolve()
            or any((folder / f).exists() for f in ("trace.jsonl", "report.json", "report.html"))):
        raise ValueError("invalid_plan")
    plan = json.loads(path.read_text("utf-8"))
    if (not plan.get("nonce") or _digest(plan) != approval
            or _digest(_manifest(plan["nonce"], contract=contract)) != approval):
        raise ValueError("stale_approval")
    # Claim before looking at a key or dispatching. Concurrent attempts cannot reuse approval.
    (folder / "used").touch(exist_ok=False)
    connection = credential()
    if connection.profile != deepseek.create_connection("fixture").profile:
        raise ValueError("unapproved_connection")
    return _record(folder, plan, deepseek.DeepSeek(connection).request)


def offline(output, *, contract=R2):
    folder = output / (REVISIONS[contract] + "-offline-" + token_hex(8))
    folder.mkdir(parents=True, exist_ok=False)
    plan = _manifest(contract=contract)
    _write(folder / "plan.json", plan)
    return _record(folder, plan)


def _capture(raw, *, contract=R2, phase=None):
    """Allow only executable structured content. Drop native IDs, messages and reasoning."""
    choice = raw["choices"][0]
    message = choice["message"]
    if choice["finish_reason"] == "tool_calls":
        calls = [call["function"] for call in message["tool_calls"]]
        value = {"calls": [{"name": call["name"], "args": decode(call["arguments"])} for call in calls]}
    else:
        obj = decode(message["content"])
        if contract == R3 and phase in ("review", "recheck"):
            allowed = {"batch", "review", "feedback", "missing", "fee_checks",
                       "confirmed_changes", "confirmed_withdrawals"}
        elif contract == R3 and phase == "repair":
            allowed = {"base_revision", "issue_id", "action", "claim", "ref", "gap"}
        elif contract == R3:
            allowed = {"answers", "question", "goal", "currency", "charges", "horizon", "output",
                       "explanation", "gaps", "fact_changes", "withdraw_questions", "condition_refs"}
        else:
            allowed = {"answers", "goal", "question", "currency", "charges", "horizon", "output", "excluded",
                       "decisions", "goals", "issues", "fee_checks", "confirmed_changes", "confirmed_withdrawals",
                       "base_revision", "issue_id", "action", "claim", "ref", "field", "gap",
                       "fact_changes", "withdraw_questions", "condition_refs", "gaps"}
        if not isinstance(obj, dict) or not set(obj) <= allowed:
            raise ValueError("unknown_response")
        value = {"data": obj}
    text = encoded(value)
    if PRIVATE.search(text) or (contract == R3 and _PRIVATE_FIELDS.search(text)):
        raise ValueError("private_data")
    return value


def _restore(item, step):
    if "calls" in item:
        calls = [{"id": f"r{step}.{n}", "type": "function",
                  "function": {"name": t["name"], "arguments": encoded(t["args"])}}
                 for n, t in enumerate(item["calls"])]
        message = {"role": "assistant", "content": None, "tool_calls": calls}
        finish = "tool_calls"
    else:
        message = {"role": "assistant", "content": encoded(item["data"])}
        finish = "stop"
    return {"choices": [{"message": message, "finish_reason": finish}],
            "usage": {"total_tokens": item["tokens"]}}


def _rebind_review(item, batch):
    """Map a *matched* R3 receipt to a fresh review. Never fix an incorrect echo."""
    old = item.get("batch")
    if not isinstance(old, str) or not _BATCH_ID.fullmatch(old):
        raise ValueError("missing_recorded_batch")
    result = {**item, "batch": batch}
    data = item.get("data", {})
    if data.get("batch") == old:
        result["data"] = {**data, "batch": batch}
    elif data.get("batch") == batch:
        raise ValueError("replay_batch_collision")
    return result


def _approved_view(packet, case, turn):
    inputs = fixtures_r2.cases()[case]
    current = inputs[turn - 1]
    expected = [(n, kind, inputs[n - 1][field])
                for n in [turn, *current["history_selection"]]
                for kind, field in (("user", "message"), ("text", "material"))]
    actual = [(doc["turn"], doc["kind"], doc["text"]) for doc in packet["documents"]]
    return (packet["request"] == current["message"] and packet["scope"]["web"] is False
            and packet["turn"] == turn and actual == expected)


class _Batch:
    """One serial transport for both sessions. Apply the shared stop line before each send."""
    def __init__(self, request=None, *, contract=R2):
        self.contract = contract
        self.request = request
        self.count = self.tokens = 0
        self.stop = ""

    def start(self, case, turn, replay=None):
        self.case, self.turn, self.replay = case, turn, replay
        self.steps = []

    def client(self, demo, key):
        if demo or key:
            raise ValueError("unexpected_client")
        return deepseek.DeepSeek(deepseek.create_connection("fixture"), transport=self)

    def __call__(self, url, body, *, timeout):
        names = [tool["function"]["name"] for tool in body.get("tools", [])]
        if (self.stop or self.count >= CAP or self.tokens >= budget.MAX_TOKENS
                or len(self.steps) >= budget.MAX_CALLS):
            raise ValueError("batch_stopped")
        if (url != URL or body["model"] != MODEL or set(names) & WEB
                or body["reasoning_effort"] != "low" or not 0 < body["max_tokens"] <= budget.MAX_OUTPUT
                or not 0 < timeout <= budget.REQUEST_SECONDS):
            self.stop = "request_out_of_scope"
            raise ValueError("request_out_of_scope")
        messages = body["messages"]
        packet = json.loads(messages[1]["content"])
        if not _approved_view(packet, self.case, self.turn):
            self.stop = "unexpected_documents"
            raise ValueError("unexpected_documents")
        phase = packet.get("phase", "agent" if names else "draft")
        step = len(self.steps) + 1
        entry = {"phase": phase, "tokens": None}
        if self.contract == R3:
            if packet.get("contract_version") != R3:
                self.stop = "unexpected_contract"
                raise ValueError(self.stop)
            if phase in ("review", "recheck"):
                batch = packet.get("batch")
                if not isinstance(batch, str) or not _BATCH_ID.fullmatch(batch):
                    self.stop = "invalid_review_batch"
                    raise ValueError(self.stop)
                entry["batch"] = batch
        # Store only error codes, paths, and the next step from the in-memory history.
        observations = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        if observations:
            entry["feedback"] = [{k: obs[k] for k in ("code", "path", "next") if k in obs}
                                 for obs in observations if "code" in obs]
        self.count += 1
        self.steps.append(entry)
        try:
            if self.request:
                raw = self.request(url, body, timeout=timeout)
            elif self.replay is not None:
                prior = self.replay[step - 1]
                if prior["phase"] != phase:
                    raise ValueError("replay_phase_changed")
                if "batch" in entry:
                    prior = _rebind_review(prior, entry["batch"])
                raw = _restore(prior, step)
            elif phase in ("review", "recheck"):
                raw = fixtures_r2.review(self.case, self.turn, packet)
            else:
                raw = fixtures_r2.draft(self.case, self.turn, step)
        except (OSError, ValueError, RuntimeError, IndexError, KeyError, TypeError):
            self.stop = "transport_error"
            raise
        usage = raw.get("usage")
        tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
        if type(tokens) is not int or tokens <= 0:
            self.stop = "usage_missing"
        else:
            entry["tokens"] = tokens
            self.tokens += tokens
            if self.tokens >= budget.MAX_TOKENS or self.count >= CAP:
                self.stop = "batch_limit"
        try:
            entry.update(_capture(raw, contract=self.contract, phase=phase))
        except (ValueError, TypeError, AttributeError, IndexError, KeyError, RecursionError):
            # A malformed provider response may still have charged for this call.
            entry["unavailable"] = True
        return raw


def _run_turn(service, session, spec, batch):
    packet = {"id": session["id"], "revision": session["revision"], "message": spec["message"],
              "history_selection": spec["history_selection"],
              "attachments": [{"name": "fixture.txt", "data": b64encode(spec["material"].encode()).decode()}]}
    preview = service.preview(packet)
    live = bool(batch.request)
    if (batch.steps or preview.get("contract_version") != batch.contract or preview["controlled"] is not (not live)
            or preview["scope"]["web"] or preview["message"] != spec["message"]
            or [m["content"] for m in preview["materials"]] != [spec["material"]]
            or [h["number"] for h in preview["history"]] != spec["history_selection"]
            or live and (preview["recipient"] != URL or preview["model"] != MODEL)):
        raise TraceError("preview_mismatch")
    grant = {k: preview[k] for k in ("id", "revision", "preview_id")}
    job_id = service.start({**grant, "consent": True})["job_id"]
    deadline = monotonic() + (budget.MAX_SECONDS + 2 if live else 8)
    while monotonic() < deadline:
        job = service.jobs.read(job_id)
        if job["status"] == "complete":
            return job["result"]
        if job["status"] != "running":
            break
        sleep(.05 if live else .005)
    service.jobs.cancel(job_id)
    raise TraceError("service_incomplete")


def _observe(session, batch):
    result = session["turns"][-1]["result"]
    usage, telemetry = result["usage"], result["telemetry"]
    checks = fixtures_r2.score(batch.case, batch.turn, session, result)
    checks.update(
        contract=result.get("contract_version") == telemetry["contract"] == batch.contract
                 and telemetry["version"] == trace_version(batch.contract),
        no_web=usage["web"] == dict(search=0, read=0, http=0)
               and telemetry["http_sent"] == telemetry["http_received"] == 0,
        accounting=usage["calls"] == len(batch.steps) and not usage["usage_missing"]
                   and usage["total_tokens"] == sum(s["tokens"] or 0 for s in batch.steps),
        completed_review=any(s["phase"] == "review" for s in batch.steps),
        transport=batch.stop in ("", "batch_limit"))
    claims = []
    for c in result["claims"]:
        claim = {k: c[k] for k in ("id", "text", "verdict", "targets", "depends_on") if k in c}
        claim["refs"] = [{k: ref[k] for k in ("turn_id", "version", "offset", "quote")}
                         for ref in c.get("evidence", [])]
        if c.get("calculation"):
            calc = c["calculation"]
            claim["amount"] = calc["value"]
            claim["role"] = calc["billing"]["role"]
        claims.append(claim)
    if "provider_timeout" in result.get("diagnostics", []):
        batch.stop = "timeout"
    return {"status": result["status"], "checks": checks, "passed": all(checks.values()),
            "answer": result["answer"], "review_status": result["review_status"], "claims": claims,
            "repair": result.get("repair"), "interface_errors": sum(
                t["errors"] for t in telemetry["tools"].values()),
            "questions": [{k: q[k] for k in ("id", "state", "by")} for q in result["questions"]],
            "issues": [i["code"] for i in result["issues"]], "tools": telemetry["tools"],
            "diagnostics": result["diagnostics"], "elapsed_seconds": usage["elapsed_seconds"]}


def _execute(request=None, recorded=None, *, contract=R2):
    batch = _Batch(request, contract=contract)
    for case, tasks in fixtures_r2.cases().items():
        with TemporaryDirectory() as root:
            # The replay and offline modes never switch this service to external operation.
            service = Service(Path(root), v25=contract, live_r2=bool(request), client_factory=batch.client)
            session = service.new()
            for turn, spec in enumerate(tasks, 1):
                steps = next(recorded) if recorded is not None else None
                batch.start(case, turn, steps)
                row = {"schema_version": trace_version(contract), "contract_version": contract,
                       "case": case, "turn": turn,
                       "history": spec["history_selection"], "steps": batch.steps}
                try:
                    session = _run_turn(service, session, spec, batch)
                    row.update(_observe(session, batch))
                except TraceError:
                    batch.stop = batch.stop or "service_incomplete"
                    row.update(passed=False, checks={"service": False}, answer="")
                if not row["passed"]:
                    batch.stop = batch.stop or "critical_check_failed"
                if PRIVATE.search(encoded(row)):
                    batch.stop = "private_data"
                    row = {**{k: row[k] for k in ("schema_version", "contract_version", "case", "turn")},
                           "steps": [{"tokens": s["tokens"], "unavailable": True} for s in batch.steps],
                           "passed": False, "checks": {"privacy": False}, "answer": ""}
                row["stop_reason"] = batch.stop
                yield row
                if batch.stop:
                    return


def _report(plan, rows):
    live = plan["nonce"] is not None
    steps = [s for r in rows for s in r["steps"]]
    done = sum(r["passed"] for r in rows)
    tasks = sum(all(any(row["case"] == key and row["turn"] == n and row["passed"]
                        for row in rows) for n in (1, 2)) for key in fixtures_r2.cases())
    return {"mode": ("live-v25-" if live else "offline-v25-") + REVISIONS[plan["contract_version"]],
            "external_calls": len(steps) if live else 0, "scripted_calls": 0 if live else len(steps),
            "total_tokens": sum(s["tokens"] or 0 for s in steps),
            "unknown_usage": sum(s["tokens"] is None for s in steps),
            "planned_turns": len(RUNS), "completion": [done, len(RUNS)], "tasks": [tasks, len(fixtures_r2.cases())],
            "not_run": [f"{k}-{n}" for k, n in RUNS[len(rows):]],
            "manual_review": "待人工核对" if live else "模拟判定，仅核对程序行为",
            "stop_reason": rows[-1]["stop_reason"], "trace_sha256": _digest(rows), "plan_sha256": _digest(plan),
            "turns": [{k: r[k] for k in ("case", "turn", "passed", "checks", "elapsed_seconds", "diagnostics",
                                         "repair", "interface_errors",
                                         "answer", "questions", "issues", "claims", "tools") if k in r} for r in rows]}


def _record(folder, plan, request=None):
    rows = []
    trace = folder / "trace.jsonl"
    with trace.open("x", encoding="utf-8") as stream:
        for row in _execute(request, contract=plan["contract_version"]):
            rows.append(row)
            stream.write(encoded(row) + "\n")
            stream.flush()
            report = _report(plan, rows)
            print(row["case"], row["turn"], "自动检查通过" if row["passed"] else "未通过", flush=True)
            _write(folder / "report.json", report)
            version = REVISIONS[plan["contract_version"]].upper()
            view = (f"<!doctype html><html lang=zh-CN><meta charset=utf-8><title>V2.5 {version} 回归</title>"
                    "<style>body{max-width:62rem;margin:auto;padding:1rem}pre{white-space:pre-wrap}</style>"
                    f"<h1>{report['mode']}</h1><p>{report['manual_review']}</p><pre>"
                    + escape(json.dumps(report, ensure_ascii=False, indent=2)) + "</pre></html>")
            (folder / "report.html").write_text(view, encoding="utf-8")
    print(f"自动检查 {report['completion'][0]}/4 轮，{report['tasks'][0]}/2 案。"
          f"真实请求 {report['external_calls']} 次。{report['manual_review']}。", folder / "report.html")
    return 0 if report["completion"][0] == len(RUNS) else 1


def _stable(row):
    """Ignore the generated challenge, but compare every wrong or missing response verbatim."""
    stable = {k: v for k, v in row.items() if k != "elapsed_seconds"}
    if row["contract_version"] == R3:
        stable["steps"] = []
        for entry in row["steps"]:
            step = entry.copy()
            if "batch" in entry:
                request_id = step.pop("batch")
                data = step.get("data", {})
                step["matched_batch"] = data.get("batch") == request_id
                if step["matched_batch"]:
                    step["data"] = {k: v for k, v in data.items() if k != "batch"}
            stable["steps"].append(step)
    return encoded(stable)


def compare(path, plan, report):
    contract = plan["contract_version"]
    if contract not in REVISIONS or encoded(plan) != encoded(_manifest(plan["nonce"], contract=contract)):
        raise TraceError("incompatible_manifest")
    text = path.read_text("utf-8")
    if PRIVATE.search(text) or (contract == R3 and _PRIVATE_FIELDS.search(text)):
        raise TraceError("private_data")
    rows = [json.loads(line) for line in text.splitlines()]
    if (not rows or [(r["case"], r["turn"]) for r in rows] != RUNS[:len(rows)]
            or any(r["contract_version"] != contract or r["schema_version"] != trace_version(contract) for r in rows)
            or any(r["stop_reason"] for r in rows[:-1]) or len(rows) < len(RUNS) and not rows[-1]["stop_reason"]
            or encoded(report) != encoded(_report(plan, rows))):
        raise TraceError("invalid_trace")
    # Never let a recorded delivery endpoint, credential, or system message drive a replay.
    checks = []
    play = _execute(recorded=iter(r["steps"] for r in rows), contract=contract)
    try:
        for row in rows:
            available = bool(row["steps"]) and all("data" in s or "calls" in s for s in row["steps"])
            current = next(play, None) if available else None
            checks.append({"case": row["case"], "turn": row["turn"],
                           "matched": current is not None and _stable(row) == _stable(current),
                           "passed": current is not None and current["passed"],
                           "comparison": "replay" if available else "replay_unavailable"})
            if current is None:
                break
    finally:
        play.close()
    return {"source_contract": contract, "runtime_contract": contract, "external_calls": 0,
            "recording_mode": report["mode"], "cases": checks}
