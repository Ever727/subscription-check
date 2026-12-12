"""Legacy extraction/fixed-cost regression through isolated application handlers.

This runner deliberately disables the answer writer and does not exercise the
production model-planned calculation flow. Live mode measures extraction only.
"""
import base64
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import tempfile
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

import app
import chat_agent
from tests.acceptance.cases import select_cases
from tests.acceptance.checks import evaluate, model_findings, review_decisions
from tests.acceptance.report import atomic, write_plan_html, write_report
from conversations import ConversationStore
from model_api import ModelError, connect, structured_json
from model_profiles import Connection, read_profile
from sessions import Sessions

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "myworkspace" / "acceptance"
IMAGE_ROOT = ROOT / "docs" / "acceptance" / "images"
VERSION = 1
EVALUATION_SCOPE = "legacy_extraction_fixed_cost_and_state"
LEGACY_PLAN_FIELDS = ("same_subscription", "months", "duration_quote", "duration_explicit", "focus", "service", "channel")
CODE_FILES = ("app.py", "agent.py", "answer_writer.py", "calculation_tool.py", "chat_agent.py", "conversation_context.py",
              "cost_plan.py", "cost_duration.py", "duration.py", "exit_task.py", "materials.py",
              "model_api.py", "model_profiles.py", "subscription.py", "task_types.py", "sessions.py", "conversations.py",
              "web_scope.py", "web_tools.py", "web_research.py", "web_selection.py", "web_evidence.py", "evidence_scope.py", "analysis_jobs.py", "tests/__init__.py")


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def code_digest():
    paths = [ROOT / name for name in CODE_FILES] + sorted(Path(__file__).resolve().parent.glob("*.py"))
    return digest({path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths})


def now():
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def new_directory(label):
    path = OUTPUT / (datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d-%H%M%S") + "-" + label + "-" + uuid4().hex[:6])
    path.mkdir(parents=True, exist_ok=False)
    return path


def images_for(cases):
    names = {step["image"] for case in cases for step in case["steps"] if step.get("image")}
    # Names are compiled into public cases, never taken from user-supplied paths.
    return {name: (IMAGE_ROOT / name).read_bytes() for name in sorted(names)}


def material_manifest(cases, images):
    return [{"id": case["id"], "title": case["title"], "frozen": case["frozen"], "steps": [
        {**{k: deepcopy(step[k]) for k in ("message", "image", "scope", "kind", "review")},
         "image_sha256": hashlib.sha256(images[step["image"]]).hexdigest() if step.get("image") else None,
         "expected": deepcopy(step["expect"])} for step in case["steps"]]} for case in cases]


def build_plan(cases, *, base_url="https://api.deepseek.com", model="deepseek-flash", protocol="chat",
               max_output_tokens=6000, max_calls=None, max_total_tokens=100000, timeout=85, reasoning="", continuation=None):
    profile = read_profile({"model": model, "label": "批次验收", "base_url": base_url, "protocol": protocol,
                            "auth": "key", "images": True, "pdf": False, "web": False, "max_tokens": max_output_tokens,
                            "reasoning": reasoning}, "acceptance")
    turns = sum(len(c["steps"]) for c in cases)
    replay_count = len(continuation["prefix"]) if continuation else 0
    api_calls = turns - replay_count
    max_calls = api_calls if max_calls is None else max_calls
    if type(max_calls) is not int or not 1 <= api_calls <= max_calls <= 100:
        raise ValueError("调用上限需覆盖选定轮数且不超过 100；需要更小批次时请减少用例。")
    if type(max_total_tokens) is not int or not 1 <= max_total_tokens <= 2_000_000:
        raise ValueError("累计 token 停止阈值需为 1–2,000,000。")
    if type(timeout) is not int or not 5 <= timeout <= 180:
        raise ValueError("单次超时需为 5–180 秒。")
    images = images_for(cases)
    plan = {"version": VERSION, "batch_id": uuid4().hex, "created_at": now(), "profile": asdict(profile), "code_digest": code_digest(),
            "definitions_digest": digest(cases), "cases": material_manifest(cases, images), "planned_turns": turns,
            "planned_api_calls": api_calls, "planned_replay_turns": replay_count,
            "evaluation_scope": EVALUATION_SCOPE, "analysis_mode": "legacy",
            "limits": {"max_calls": max_calls, "max_total_tokens": max_total_tokens, "timeout_seconds": timeout,
                       "retries": 0}, "data_kind": "public_synthetic_only"}
    if continuation:
        plan["continuation"] = deepcopy(continuation)
    plan["approval"] = digest(plan)
    return plan, images


def save_plan(plan, images, directory):
    atomic(directory / "plan.json", json.dumps(plan, ensure_ascii=False, indent=2))
    write_plan_html(directory / "plan.html", plan, {name: base64.b64encode(raw).decode() for name, raw in images.items()})


def validate_plan(plan, approval):
    if not isinstance(plan, dict) or plan.get("version") != VERSION or plan.get("data_kind") != "public_synthetic_only":
        raise ValueError("批次计划格式无效，请重新生成。")
    unsigned = {k: v for k, v in plan.items() if k != "approval"}
    if not approval or approval != plan.get("approval") or digest(unsigned) != approval:
        raise ValueError("批次确认标识不匹配或计划被修改；不会调用模型。")
    if plan.get("evaluation_scope") != EVALUATION_SCOPE or plan.get("analysis_mode") != "legacy":
        raise ValueError("本工具只支持旧提取、固定费用及状态的兼容验收；不支持新模型计算验收。请重新生成计划。")
    cases = select_cases(identifiers=[c["id"] for c in plan["cases"]])
    images = images_for(cases)
    if plan["code_digest"] != code_digest() or plan["definitions_digest"] != digest(cases):
        raise ValueError("程序或用例已经变化，请重新生成并核对计划。")
    if material_manifest(cases, images) != plan["cases"]:
        raise ValueError("批次材料或图片已变化，请重新生成计划。")
    profile = read_profile(plan["profile"], "acceptance")
    if asdict(profile) != plan["profile"] or profile.auth != "key" or profile.web:
        raise ValueError("批次模型配置无效。")
    limits = plan["limits"]
    turns = sum(len(c["steps"]) for c in cases)
    replay_count = 0
    continuation = plan.get("continuation")
    if continuation:
        if len(cases) != 1 or continuation.get("case_id") != cases[0]["id"]:
            raise ValueError("补测计划只能承接指定的单个用例。")
        current = load_prefix(Path(continuation["source_report"]), cases[0])
        if any(current[k] != continuation.get(k) for k in current):
            raise ValueError("历史报告或缓存响应已变化，请重新生成补测计划。")
        if current["source_profile"] != plan["profile"]:
            raise ValueError("补测需要沿用历史批次的模型参数。")
        replay_count = len(current["prefix"])
        if not isinstance(continuation.get("next_preview"), dict) or not continuation["next_preview"].get("content_digest"):
            raise ValueError("补测缺少离线准备的待发送内容。")
    api_calls = turns - replay_count
    if (plan["planned_turns"] != turns or type(limits.get("max_calls")) is not int
            or not api_calls <= limits["max_calls"] <= 100 or limits.get("retries") != 0
            or plan.get("planned_api_calls", turns) != api_calls or plan.get("planned_replay_turns", 0) != replay_count
            or type(limits.get("max_total_tokens")) is not int or not 1 <= limits["max_total_tokens"] <= 2_000_000
            or type(limits.get("timeout_seconds")) is not int or not 5 <= limits["timeout_seconds"] <= 180):
        raise ValueError("批次调用上限或超时无效。")
    return cases, images, profile


def load_prefix(path, case):
    """Read complete, consecutive response records, never a partial generation."""
    path = path.resolve()
    if path.name != "report.json" or path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("请选择本工具生成的 report.json（最多 16 MiB）。")
    raw = path.read_bytes()
    data = json.loads(raw)
    if data.get("version") != VERSION or data.get("mode") != "live":
        raise ValueError("补测只能从真实 API 批次报告开始；模拟结果不能冒充真实历史。")
    scope = data.get("evaluation_scope")
    legacy = (scope == EVALUATION_SCOPE and data.get("analysis_mode") == "legacy")
    historical = (scope == "evidence_extraction_and_state" and data.get("analysis_mode") in (None, "legacy"))
    if not (legacy or historical):
        raise ValueError("历史报告不是旧提取与固定费用验收；不能复用为本工具的兼容补测。")
    selected = [c for c in data.get("cases", []) if c.get("id") == case["id"]]
    if len(selected) != 1 or selected[0].get("planned_turns") != len(case["steps"]):
        raise ValueError("历史报告中没有匹配的多轮用例。")
    profile = read_profile(data["profile"], "acceptance")
    if profile.auth != "key" or asdict(profile) != data["profile"]:
        raise ValueError("历史批次模型配置不完整。")
    prefix = []
    for turn in selected[0]["turns"]:
        if "first_answer" not in turn or "extraction" not in turn:
            break
        number = len(prefix) + 1
        if turn.get("number") != number:
            raise ValueError("历史响应轮次不连续。")
        receipts = [c for c in data.get("calls", []) if c.get("case") == case["id"] and c.get("turn") == number and c.get("status") == "responded"]
        if len(receipts) != 1:
            raise ValueError("历史轮次缺少唯一的已返回调用记录。")
        client = FixedClient()
        client.response = turn["extraction"]
        if public_extraction(client.create()) != turn["extraction"]:
            raise ValueError("历史提取摘要不完整或含非预期字段，不能自动承接。")
        prefix.append({"number": number, "extraction": deepcopy(turn["extraction"]),
                       "preview_digest": turn["preview"]["content_digest"], "answer_digest": digest(turn["first_answer"])})
    if not 0 < len(prefix) < len(case["steps"]):
        raise ValueError("本用例没有可承接的未完成追问；已完成轮次不重复调用。")
    return {"case_id": case["id"], "source_report": str(path), "source_sha256": hashlib.sha256(raw).hexdigest(),
            "source_profile": asdict(profile), "prefix": prefix}


def prepare_continuation(path, case_id, directory):
    """Rebuild known context offline and expose the exact next prompt for consent."""
    cases = select_cases(identifiers=case_id)
    if len(cases) != 1:
        raise ValueError("每个补测计划只承接一个未完成用例。")
    continuation = load_prefix(path, cases[0])
    profile = read_profile(continuation["source_profile"], "acceptance")
    limits = {"max_calls": len(cases[0]["steps"]) - len(continuation["prefix"]),
              "max_total_tokens": 100000, "timeout_seconds": 85, "retries": 0}
    images = images_for(cases)
    report = run_batch(cases, images, profile, directory / "preflight", continuation=continuation,
                       preflight=True, limits=limits)
    if report["cases"][0]["status"] != "ready_for_live":
        raise ValueError("历史响应未通过离线复核，未生成付费计划。请查看 " + str(directory / "preflight/report.html"))
    continuation["next_preview"] = report["cases"][0]["turns"][-1]["preview"]
    plan, _ = build_plan(cases, base_url=profile.base_url, model=profile.model, protocol=profile.protocol,
                         max_output_tokens=profile.max_tokens, reasoning=profile.reasoning, continuation=continuation,
                         max_calls=limits["max_calls"])
    # Keep every provider parameter, including non-default JSON/temperature settings.
    plan["profile"] = asdict(profile)
    plan["approval"] = digest({k: v for k, v in plan.items() if k != "approval"})
    validate_plan(plan, plan["approval"])
    save_plan(plan, images, directory)
    return plan


def claim_plan(approval, *, root=OUTPUT):
    """An approved batch runs once, including failures/interruptions. No resume."""
    if len(approval) != 64 or any(char not in "0123456789abcdef" for char in approval):
        raise ValueError("批次标识无效。")
    directory = root / "claims"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (approval + ".json")
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as error:
        raise ValueError("此批次已启动过，不能重复使用；请先核对报告，需要重跑时生成新的小批次计划。") from error
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        json.dump({"approval": approval, "claimed_at": now(), "retries": 0}, output)


class BatchStopped(Exception):
    pass


class FixedClient:
    """A programmed extraction fixture, emphatically NOT a recognition model."""
    last_usage = {}
    response = None

    def create(self, **options):
        return {"status": "completed", "output": [{"type": "message", "content": [
            {"type": "output_text", "text": json.dumps(self.response, ensure_ascii=False)}]}]}


def public_extraction(response):
    try:
        value = structured_json(response)
    except (ValueError, TypeError, KeyError, RecursionError):
        return {}
    if not isinstance(value, dict):
        return {}
    result = {"plan": {}}
    if isinstance(value.get("plan"), dict):
        result["plan"] = {k: v[:500] if isinstance(v, str) else v for k, v in value["plan"].items()
                          if k in LEGACY_PLAN_FIELDS and isinstance(v, (str, bool, int, type(None)))}
    for key in ("findings", "observations", "cautions"):
        result[key] = [{k: v[:500] for k, v in entry.items() if k in (
            "field", "value", "quote", "source_id", "location", "kind") and isinstance(v, str)}
            for entry in value.get(key, [])[:100] if isinstance(entry, dict)] if isinstance(value.get(key), list) else []
    return result


def token_count(usage):
    if type(usage.get("total_tokens")) is int and usage["total_tokens"] >= 0:
        return usage["total_tokens"]
    for a, b in (("input_tokens", "output_tokens"), ("prompt_tokens", "completion_tokens")):
        if all(type(usage.get(k)) is int and usage[k] >= 0 for k in (a, b)):
            return usage[a] + usage[b]
    return None


class MeasuredClient:
    def __init__(self, inner, report, checkpoint, *, live):
        self.inner, self.report, self.checkpoint, self.live = inner, report, checkpoint, live
        self.expected_content = None
        self.replay_response = None
        self.extraction = {}
        self.case_id, self.number = "", 0

    def create(self, **options):
        if (options.get("tools") or options.get("input") != [{"role": "user", "content": self.expected_content}]
                or self.expected_content is None):
            raise BatchStopped("实际待发内容与已生成的预览不一致；未发出此请求。")
        if self.replay_response is not None:
            fixed = FixedClient()
            fixed.response = self.replay_response
            response = fixed.create()
            self.extraction = public_extraction(response)
            self.report.setdefault("replayed_turns", []).append({"case": self.case_id, "turn": self.number,
                                                                "origin": "recorded_response", "external_call": False})
            self.replay_response = None
            self.expected_content = None
            self.checkpoint()
            return response
        calls = self.report["calls"]
        if len(calls) >= self.report["max_calls"]:
            raise BatchStopped("已达到调用次数上限。")
        if self.live and calls:
            counts = [token_count(c.get("usage", {})) for c in calls]
            if any(count is None for count in counts):
                raise BatchStopped("上一调用未返回完整用量；停止后续调用，请核对服务商账单。")
            if sum(counts) >= self.report["max_total_tokens"]:
                raise BatchStopped("已达到累计 token 停止阈值。")
        entry = {"case": self.case_id, "turn": self.number, "status": "attempting", "started_at": now(), "usage": {}}
        # Keep the frozen batch ceiling explicit, even when the application
        # delegates its ceiling to the selected model profile.
        approved_limit = self.report.get("profile", {}).get("max_tokens")
        if approved_limit is not None:
            options = {**options, "max_output_tokens": approved_limit}
            entry["max_output_tokens"] = approved_limit
        calls.append(entry)
        self.extraction = {}
        self.inner.last_usage = {}  # Failure must not inherit previous call's usage.
        self.inner.last_response_meta = {}
        self.checkpoint()  # Persist attempt before external I/O; interrupted calls are not retried.
        start = perf_counter()
        try:
            response = self.inner.create(**options)
            self.extraction = public_extraction(response)
            entry["status"] = "responded"
            return response
        except BaseException:
            entry["status"] = "interrupted_or_failed"
            raise
        finally:
            entry["elapsed_ms"] = round((perf_counter() - start) * 1000)
            usage = getattr(self.inner, "last_usage", {})
            entry["usage"] = {k: v for k, v in usage.items() if type(v) is int and v >= 0 and k in (
                "input_tokens", "output_tokens", "prompt_tokens", "completion_tokens", "total_tokens",
                "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")} if isinstance(usage, dict) else {}
            metadata = getattr(self.inner, "last_response_meta", {})
            allowed = {"finish_reason": ("stop", "length", "content_filter", "tool_calls", "function_call", "insufficient_system_resource", "aborted", "unknown"),
                       "content_state": ("missing", "non_text", "text", "blank"),
                       "status": ("completed", "incomplete", "failed", "cancelled", "queued", "in_progress", "unknown"),
                       "incomplete_reason": ("max_output_tokens", "content_filter", "unknown")}
            entry["response_meta"] = {k: v for k, v in metadata.items() if k in allowed and isinstance(v, str) and v in allowed[k]} if isinstance(metadata, dict) else {}
            if isinstance(metadata, dict) and type(metadata.get("reasoning_tokens")) is int and metadata["reasoning_tokens"] >= 0:
                entry["response_meta"]["reasoning_tokens"] = metadata["reasoning_tokens"]
            self.expected_content = None
            self.checkpoint()


class Profiles:
    def __init__(self, connection):
        self.connection = connection

    def resolve(self, identifier):
        if identifier not in (None, "", self.connection.profile.id):
            raise ValueError("验收模型不匹配。")
        return self.connection

    def listing(self):
        return {"web_model_id": ""}


def preview_record(preview):
    content = []
    for part in preview["content"]:
        if part["type"] == "input_image":
            raw = base64.b64decode(part["image_url"].partition(",")[2])
            content.append({"type": "input_image", "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)})
        else:
            content.append(deepcopy(part))
    return {"recipient": preview["recipient"], "model": preview["model"], "summary": preview["summary"],
            "content": content, "content_digest": digest(preview["content"])}


def run_batch(cases, images, profile, directory, *, mode="offline", key="", limits=None, inner=None, unit_tests=None,
              continuation=None, preflight=False):
    if mode not in ("offline", "live"):
        raise ValueError("无效的验收模式。")
    if preflight and (mode != "offline" or not continuation):
        raise ValueError("补测准备必须只在离线模式下进行。")
    if continuation and (len(cases) != 1 or cases[0]["id"] != continuation["case_id"]
                         or not 0 < len(continuation["prefix"]) < len(cases[0]["steps"])):
        raise ValueError("补测轮次与所选用例不匹配。")
    prefix = continuation["prefix"] if continuation else []
    limits = limits or {"max_calls": sum(len(c["steps"]) for c in cases), "max_total_tokens": 100000, "timeout_seconds": 85}
    report = {"version": VERSION, "mode": mode, "started_at": now(), "status": "running", "code_digest": code_digest(),
              "profile": asdict(profile), "planned_turns": sum(len(c["steps"]) for c in cases),
              "evaluation_scope": EVALUATION_SCOPE, "analysis_mode": "legacy",
              "max_calls": limits["max_calls"], "max_total_tokens": limits["max_total_tokens"],
              "unit_tests": unit_tests, "calls": [], "cases": [
                  {"id": c["id"], "title": c["title"], "frozen": c["frozen"], "planned_turns": len(c["steps"]),
                   "status": "pending", "turns": []} for c in cases]}
    if continuation:
        report["continuation"] = {"source_report": continuation["source_report"], "source_sha256": continuation["source_sha256"],
                                  "cached_prefix_turns": len(prefix), "new_api_turns": report["planned_turns"] - len(prefix),
                                  "preflight_only": preflight}
        report["replayed_turns"] = []
    directory.mkdir(parents=True, exist_ok=True)
    checkpoint = lambda: write_report(directory, report, key)
    checkpoint()
    connection = Connection(profile, key)
    live = mode == "live"
    if inner is None:
        inner = connect(connection) if live else FixedClient()
    inner.timeout = limits["timeout_seconds"]
    measured = MeasuredClient(inner, report, checkpoint, live=live)
    original_analyze = app.analyze_chat
    original_plan_turn = chat_agent.plan_turn

    def legacy_analyze(data, *args, **kwargs):
        # Local to this regression process: the production handler remains model-only.
        return original_analyze({**data, "analysis_mode": "legacy"}, *args, **kwargs)

    def legacy_plan_turn(*args, **kwargs):
        # A current provider follows TURN_FORMAT and may return duration_intent,
        # which otherwise enables model mode independently of analysis_mode.
        # Use exactly the old plan fields retained by the replay record so live
        # extraction and its later cached replay exercise the same legacy path.
        intake = deepcopy(original_plan_turn(*args, **kwargs))
        intake["plan"] = {k: v for k, v in intake["plan"].items() if k in LEGACY_PLAN_FIELDS}
        # This runner's cache records extraction/fixed-cost behavior, not the
        # separate legacy model-plan engine retained for historical contexts.
        intake.pop("calculation", None)
        return intake

    # No normal app process, config, history, or entered key is read or modified.
    with tempfile.TemporaryDirectory(prefix="subscription-batch-") as temporary:
        history = ConversationStore(Path(temporary) / "history.sqlite3")
        history.initialize()
        sessions = Sessions(history)
        network_guard = patch.object(socket.socket, "connect", side_effect=AssertionError("offline network denied"))
        with patch.multiple(app, HISTORY=history, SESSIONS=sessions, PROFILES=Profiles(connection)), \
                patch.object(app, "analyze_chat", side_effect=legacy_analyze), \
                patch.object(chat_agent, "plan_turn", side_effect=legacy_plan_turn), \
                patch.object(app, "compose_answer", return_value=None), \
                patch.object(app, "connect", return_value=measured), \
                patch.object(app, "search_public_web", side_effect=ModelError("此材料验收批次不包含公开网页查询。")):
            if not live:
                network_guard.start()
            try:
                for case_index, case in enumerate(cases):
                    row = report["cases"][case_index]
                    row["status"] = "running"
                    identifier, revision, previous_task = uuid4().hex, 0, None
                    try:
                        for number, step in enumerate(case["steps"], 1):
                            cached = prefix[number - 1] if number <= len(prefix) else None
                            label = "历史响应离线回放" if cached else "待发送预览" if preflight else "真实 API" if live else "固定响应"
                            print(f'[{case_index + 1}/{len(cases)}] {case["id"]} 第 {number}/{len(case["steps"])} 轮 · {label}', flush=True)
                            start = perf_counter()
                            old_turns = deepcopy(sessions.read(identifier)["turns"]) if number > 1 else []
                            request = {"conversation_id": identifier, "after_turn": number - 1, "revision": revision,
                                       "message": step["message"], "update_kind": step["kind"], "scope": step["scope"], "attachments": []}
                            if step.get("image"):
                                request["attachments"] = [{"name": "synthetic.png", "data": base64.b64encode(images[step["image"]]).decode()}]
                            count_before = len(report["calls"])
                            preview = app.preview_request(request)
                            if len(report["calls"]) != count_before:
                                raise BatchStopped("本地预览触发了模型调用。")
                            result = {"number": number, "preview": preview_record(preview), "invariants": [],
                                      "origin": "recorded_response" if cached else "pending" if preflight else "live" if live else "fixed_fixture"}
                            row["turns"].append(result)
                            if cached and result["preview"]["content_digest"] != cached["preview_digest"]:
                                raise BatchStopped("历史轮次的输入或上下文已变化，不能复用原响应；没有追加付费调用。")
                            if continuation and number == len(prefix) + 1:
                                if preflight:
                                    row["status"] = "ready_for_live"
                                    break
                                if result["preview"]["content_digest"] != continuation["next_preview"]["content_digest"]:
                                    raise BatchStopped("补测实际上下文与确认的预览不一致；未发出本次请求。")
                            if step["expect"].get("scope_reset") and preview["summary"]:
                                raise BatchStopped("更换任务后的预览仍携带旧上下文。")
                            measured.expected_content = deepcopy(preview["content"])
                            measured.case_id, measured.number = case["id"], number
                            measured.replay_response = deepcopy(cached["extraction"]) if cached else None
                            if not live:
                                inner.response = deepcopy(step["mock"])
                            sent = app.chat_request({"preview_id": preview["preview_id"], "consent": True, "model_id": profile.id})
                            revision = sent["revision"]
                            context = deepcopy(sessions.sessions[identifier]["context"])
                            result["extraction"] = deepcopy(measured.extraction)
                            result["model_checks"] = model_findings(case, number, measured.extraction)
                            result["first_answer"] = deepcopy(sent["answer"])
                            if cached and digest(result["first_answer"]) != cached["answer_digest"]:
                                raise BatchStopped("历史响应重放后的首次判断与原记录不同；需要先离线复核，不继续付费。")
                            result["first_checks"] = evaluate(case, step["expect"], sent["answer"], context)
                            preserved = sessions.read(identifier)["turns"][:-1] == old_turns
                            result["invariants"].append({"label": "历史轮次未被改写", "passed": preserved})
                            stored = history.snapshot(identifier)
                            persisted = (sent["saved"] and stored["revision"] == revision
                                         and len(stored["turns"]) == number
                                         and digest(stored["context"]) == digest(context)
                                         and digest(stored["turns"][-1]["answer"]) == digest(sent["answer"]))
                            result["invariants"].append({"label": "会话自动保存到隔离测试库", "passed": persisted})
                            result["invariants"].append({"label": "预览与发送内容一致", "passed": True})
                            if step["expect"].get("scope_reset"):
                                result["invariants"].append({"label": "更换范围建立新任务", "passed": previous_task != context["task_id"]})
                                sources = context.get("findings", []) + context.get("observations", [])
                                result["invariants"].append({"label": "新任务不沿用旧依据", "passed": all(s.get("turn", 0) >= number for _, _, s in sources)})
                            if step.get("image"):
                                saved_bytes = sessions.attachment(identifier, number, 1)[2]
                                result["invariants"].append({"label": "会话附件与外发图片相同", "passed": saved_bytes == images[step["image"]]})
                            decisions, refused = review_decisions(case, step, sent["answer"], context)
                            if step.get("review"):
                                result["simulated_review"] = {"label": "脚本按预设依据模拟核对，非人工核对", "decisions": decisions, "refused": refused}
                            if refused:
                                row["status"], row["error"] = "needs_manual_review", "；".join(refused)
                                break
                            if decisions:
                                reviewed = app.confirm_request({"conversation_id": identifier, "revision": revision,
                                    "turn": number, "confirmed": True, "decisions": decisions})
                                revision = reviewed["revision"]
                                context = deepcopy(sessions.sessions[identifier]["context"])
                                result["after_review_answer"] = deepcopy(reviewed["answer"])
                                result["after_review_checks"] = evaluate(case, step.get("after_review", step["expect"]), reviewed["answer"], context)
                            # Do not carry unreviewed guesses into a purported verified follow-up.
                            if step.get("review") and sessions.read(identifier)["turns"][-1]["answer"].get("reviews"):
                                row["status"], row["error"] = "needs_manual_review", "尚有计划外待核对项；不继续本用例的追问。"
                                break
                            if cached and any(not c["passed"] for group in ("first_checks", "after_review_checks", "invariants") for c in result.get(group, [])):
                                raise BatchStopped("历史响应未通过当前检查，停止补测；没有追加付费调用。")
                            previous_task = context["task_id"]
                            result["elapsed_ms"] = round((perf_counter() - start) * 1000)
                            checkpoint()
                        if row["status"] == "running":
                            checks = [c for t in row["turns"] for k in ("first_checks", "after_review_checks", "invariants") for c in t.get(k, [])]
                            row["status"] = "passed" if checks and all(c["passed"] for c in checks) else "failed"
                    except (ModelError, BatchStopped) as error:
                        row["status"], row["error"] = "error", str(error)
                        report["stop_reason"] = "请求失败或达到上限，已停止整个批次；不自动重试。" + str(error)
                        break
                    except Exception as error:
                        # Do not record arbitrary exception text/tracebacks: provider content can contain secrets.
                        row["status"], row["error"] = "error", "本地执行失败：" + type(error).__name__
                        report["stop_reason"] = row["error"]
                        break
                    finally:
                        if identifier in sessions.sessions:
                            sessions.end({"conversation_id": identifier, "revision": sessions.sessions[identifier]["revision"]}, delete=True)
                        checkpoint()
            except KeyboardInterrupt:
                report["stop_reason"] = "用户中断。已发出但未返回的请求可能计费，不会自动重发。"
                for row in report["cases"]:
                    if row["status"] == "running":
                        row["status"] = "interrupted"
            finally:
                if not live:
                    network_guard.stop()
    for row in report["cases"]:
        if row["status"] == "pending":
            row["status"] = "not_run"
    report["status"] = ("prepared" if preflight else "completed") if not report.get("stop_reason") else "stopped"
    report["passed"] = all(c["status"] == "passed" for c in report["cases"]) and (unit_tests or {}).get("status") != "failed"
    report["finished_at"] = now()
    checkpoint()
    return report
