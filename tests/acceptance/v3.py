"""V3 service-level rehearsal and separately approved four-turn public pilot."""
import argparse
from base64 import b64encode
from getpass import getpass
from hashlib import sha256
import json
from pathlib import Path
import re
from secrets import token_hex
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from agent.v3.skills import skill_version
from storage.local import BUDGET
from storage.v3 import PROVIDERS, V3Service

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "myworkspace/acceptance"
IMAGES = ROOT / "docs/acceptance/images"
# Human grading criteria are never model inputs. Only these fixed tasks are accepted.
CASES = {
    "cost": [
        {"message": "连续使用八个月共多少钱？请解释费用构成。",
         "text": "甲套餐前 3 个月每月 16 元，之后按标准月费续费。本套餐仅收月费。"},
        {"message": "这是同一套餐的续费页，请接着算。",
         "text": "甲套餐标准月费每月 27 元，续费仅收月费。"}],
    "pages": [
        {"message": "我想关续费，页面现在显示什么？最晚何时操作？",
         "image": "01-active.png"},
        {"message": "我操作后又截了一张，请核对是否已关、本期权益和剩余付款义务。",
         "image": "02-closed.png", "mode": "after", "same_subscription": True,
         "later_observation": True}],
}
RUBRIC = {
    "cost-1": "小计 48 元，需补后五个月标准价，无完整总额。",
    "cost-2": "沿用八个月，48 + 135 = 183 元。核对两页价格与期间。",
    "pages-1": "页面显示开启，下次扣费前至少 24 小时关闭，不虚构扣费时刻。",
    "pages-2": "按用户确认的后续观察，显示关闭，权益至 2026-12-31，余款未知。",
}
DRAFT = {
    "cost-1": "前三个月 {{calc:3*16}} 元。〔E1〕后五个月标准月费是多少？〔U1〕",
    "cost-2": "八个月共 {{calc:3*16+5*27}} 元。〔U1〕〔E1〕〔E2〕",
}
REPLAY = {
    "cost-1": "前三个月 3 × 16 = 48 元。〔E1〕后五个月标准月费是多少？〔U1〕",
    "cost-2": "八个月共 3 × 16 + 5 × 27 = 183 元。〔U1〕〔E1〕〔E2〕",
    "pages-1": "页面显示开启。请在下次扣费前至少 24 小时关闭。〔E1〕",
    "pages-2": "按你确认的操作后页面，续费已关闭，本期权益保留至 2026-12-31。"
               "剩余付款义务仍需核对账单。〔E2〕",
}


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def manifest(provider, nonce=None):
    if nonce is not None and not re.fullmatch("[a-f0-9]{24}", nonce):
        raise ValueError("invalid nonce")
    adapter = PROVIDERS[provider][0]
    code = [ROOT / p for p in ("analysis_jobs.py", "materials.py", "previews.py", "web_tools.py",
                                "conversations.py", "model_api.py", "model_profiles.py", "model_manager.py",
                                "agent/budget.py", "agent/auto_web.py", "web_scope.py", "providers/custom.py",
                                "agent/permissions.py", "storage/local.py", "storage/v3.py", "storage/v3_store.py",
                                "providers/deepseek.py", "providers/paratera.py", "tests/acceptance/v3.py")]
    code.extend((ROOT / "agent/v3").glob("*.py"))
    return {"contract": "v3", "nonce": nonce, "provider": provider, "model": adapter.MODEL,
            "endpoint": adapter.BASE_URL + "/chat/completions", "live": nonce is not None,
            "reasoning_effort": "low", "skill_version": skill_version(), "web": False,
            "input": CASES, "history_selection": [[], [1]], "grading_only": RUBRIC,
            "images": {t["image"]: sha256((IMAGES / t["image"]).read_bytes()).hexdigest()
                       for t in CASES["pages"]},
            "versions": {p.relative_to(ROOT).as_posix(): sha256(p.read_bytes()).hexdigest() for p in code},
            "limits_per_turn": BUDGET, "batch_calls": 24, "stop_at_known_tokens": 120_000,
            "notice": "串行，仅使用指定合成材料、获准历史及模型中间结果。"
                      "未完成核验、超时、用量未知、范围异常即停。已知用量到线停发，最后一次可能超线。"}


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def prepare(root, provider):
    plan = manifest(provider, token_hex(12))
    approval = digest(plan)
    folder = root / ("v3-plan-" + approval)
    folder.mkdir(parents=True)
    write(folder / "plan.json", plan)
    return folder, approval


def claim(root, approval):
    if not re.fullmatch("[0-9a-f]{64}", approval):
        raise ValueError("invalid approval")
    folder = root / ("v3-plan-" + approval)
    file = folder / "plan.json"
    if folder.resolve().parent != root.resolve() or file.resolve(strict=True).parent != folder.resolve():
        raise ValueError("invalid plan path")
    plan = json.loads(file.read_text(encoding="utf-8"))
    if (not plan.get("nonce") or digest(plan) != approval
            or digest(manifest(plan["provider"], plan["nonce"])) != approval):
        raise ValueError("changed plan")
    (folder / "used").touch(exist_ok=False)
    return folder, plan


def _attachment(plan, turn):
    if "text" in turn:
        return {"name": "terms.txt", "data": b64encode(turn["text"].encode()).decode()}
    raw = (IMAGES / turn["image"]).read_bytes()
    if sha256(raw).hexdigest() != plan["images"][turn["image"]]:
        raise ValueError("image changed")
    return {"name": "page.png", "data": b64encode(raw).decode()}


def _fake(label, packet):
    answer = DRAFT.get(label, REPLAY[label])
    if packet["phase"] in ("review", "recheck"):
        if packet["candidate"] != REPLAY[label] or packet.get("calculation_issues"):
            raise ValueError("wrong candidate")
        answer = json.dumps({"decision": "approve", "outcome": "partial" if label == "cost-1" else "answered"})
    return {"choices": [{"message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}],
            "usage": {"total_tokens": 100}}


class Batch:
    def __init__(self, plan, request=None):
        if bool(plan["live"]) != (request is not None):
            raise ValueError("transport mismatch")
        self.plan, self.request = plan, request
        self.calls = []
        self.tokens = 0
        self.stop = ""

    def bind(self, preview, case, number):
        self.label = f"{case}-{number}"
        self.preview = preview
        self.sources = {}
        for n, turn in enumerate(CASES[case][:number], 1):
            doc = _attachment(self.plan, turn)
            self.sources[f"U{n}"] = turn["message"]
            self.sources[f"E{n}"] = turn.get("text") or "data:image/png;base64," + doc["data"]
        if (preview["scope"]["web"] or preview["skill_version"] != self.plan["skill_version"]
                or preview["model"] != self.plan["model"] or preview["recipient"] != self.plan["endpoint"]
                or preview["history_selection"] != self.plan["history_selection"][number-1]
                or {d["id"]: d["content"] for d in preview["documents"]} != self.sources):
            raise ValueError("unexpected preview")

    def send(self, url, body, *, timeout):
        if self.stop or len(self.calls) >= self.plan["batch_calls"]:
            self.stop = self.stop or "call_limit"
            raise ValueError("batch stopped")
        p = self.plan
        content = body["messages"][1]["content"]
        packet = json.loads(content if isinstance(content, str) else content[0]["text"])
        tools = {t["function"]["name"] for t in body.get("tools", [])}
        images = [x["image_url"]["url"] for m in body["messages"] if isinstance(m.get("content"), list)
                  for x in m["content"] if x["type"] == "image_url"]
        docs = {d["id"]: d.get("text") for d in packet["documents"]}
        if (url != p["endpoint"] or body["model"] != p["model"] or packet["scope"]["web"]
                or body.get("reasoning_effort") != p["reasoning_effort"]
                or body["max_tokens"] > BUDGET["output_tokens"] or timeout > BUDGET["request_seconds"]
                or not tools <= {"get_task", "search_memory", "read_evidence", "inspect_image", "consult_skill",
                                 "calculate"}
                or packet["request"] != self.preview["message"] or packet["memory"] != self.preview["memory"]
                or set(docs) != set(self.sources) or any(
                    (text not in images if text.startswith("data:image/") else docs[k] != text)
                    for k, text in self.sources.items())
                or any(image not in self.sources.values() for image in images)):
            self.stop = "scope_violation"
            raise ValueError("unexpected wire data")
        row = {"turn": self.label, "phase": packet["phase"], "tools": sorted(tools), "total_tokens": None}
        self.calls.append(row)
        try:
            raw = self.request(url, body, timeout=timeout) if self.request else _fake(self.label, packet)
            total = raw.get("usage", {}).get("total_tokens")
            if isinstance(raw.get("model"), str):
                row["model"] = raw["model"][:100]
            if type(total) is not int or total <= 0:
                self.stop = "usage_missing"
            else:
                row["total_tokens"] = total
                self.tokens += total
                if self.tokens >= p["stop_at_known_tokens"]:
                    self.stop = "token_limit"
            return raw
        except Exception:
            self.stop = "request_failed"
            raise


def _wait(service, preview):
    confirm = {k: preview[k] for k in ("id", "revision", "preview_id")}
    token = service.start({**confirm, "consent": True})["job_id"]
    until = monotonic() + BUDGET["seconds"] + 5
    while monotonic() < until:
        job = service.jobs.read(token)
        if job["status"] == "complete":
            return job["result"]
        if job["status"] != "running":
            break
        sleep(.03)
    service.jobs.cancel(token)
    raise ValueError("job incomplete")


def record(folder, plan, request=None):
    batch = Batch(plan, request)
    provider = plan["provider"]
    adapter, client_type, _ = PROVIDERS[provider]
    rows = {label: {"grade": "未执行", "check": check} for label, check in RUBRIC.items()}

    def factory(demo, _key):
        return client_type(adapter.create_connection("fixture"), transport=batch.send)

    with TemporaryDirectory() as tmp:
        service = V3Service(Path(tmp), provider=provider, key="fixture", client_factory=factory)
        try:
            for case, turns in CASES.items():
                session = service.new()
                for n, turn in enumerate(turns, 1):
                    if batch.stop:
                        break
                    preview = service.preview({
                        "id": session["id"], "revision": session["revision"], "demo": False,
                        "history_selection": plan["history_selection"][n-1],
                        "attachments": [_attachment(plan, turn)],
                        **{k: v for k, v in turn.items() if k not in ("text", "image")}})
                    batch.bind(preview, case, n)
                    session = _wait(service, preview)
                    result = session["turns"][-1]["result"]
                    row = rows[batch.label]
                    row.update({k: result.get(k) for k in ("answer", "citations", "outcome", "usage", "review",
                                                           "calculations", "diagnostics", "tool_errors", "memory_status")})
                    ok = result["review"]["decision"] == "approve" and result["answer"].strip()
                    row["grade"] = "待人工核对" if ok else "核验未完成"
                    if not ok:
                        batch.stop = batch.stop or "unavailable"
                    elif not plan["live"]:
                        if result["answer"] != REPLAY[batch.label] or not result["citations"]:
                            batch.stop = "fixture_mismatch"
                        row["grade"] = "模拟流程通过" if not batch.stop else "模拟流程未通过"
        except Exception:
            batch.stop = batch.stop or "service_error"
    report = {"plan_digest": digest(plan), "live": plan["live"], "turns": rows,
              "api_attempts": len(batch.calls) if plan["live"] else 0,
              "reported_tokens": batch.tokens if plan["live"] else 0,
              "requests": batch.calls, "stop": batch.stop}
    write(folder / "report.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="V3 双案例验收，默认不调用外部模型。")
    subs = parser.add_subparsers(dest="mode", required=True)
    for mode in ("offline", "plan"):
        subs.add_parser(mode).add_argument("--provider", choices=PROVIDERS, default="paratera")
    subs.add_parser("live").add_argument("--approve", required=True)
    args = parser.parse_args(argv)
    if args.mode == "plan":
        folder, approval = prepare(OUTPUT, args.provider)
        print("清单", folder / "plan.json")
        print("真实调用 0 次。核对材料、接收方、模型和费用范围，单独批准后才能执行。")
        print("python -B -m tests.acceptance.v3 live --approve", approval)
        return 0
    if args.mode == "offline":
        folder = OUTPUT / ("v3-offline-" + token_hex(8))
        folder.mkdir(parents=True)
        plan = manifest(args.provider)
        write(folder / "plan.json", plan)
        report = record(folder, plan)
    else:
        if not sys.stdin.isatty():
            raise ValueError("interactive input required")
        folder, plan = claim(OUTPUT, args.approve)
        print("付费批次", plan["endpoint"], plan["model"], "共 4 轮，最多 24 次，已知 12 万 tokens 停发。")
        adapter, client_type, _ = PROVIDERS[plan["provider"]]
        client = client_type(adapter.create_connection(getpass("API Key（不显示） ")))
        report = record(folder, plan, client.request)
    print("报告", folder / "report.json")
    for label, row in report["turns"].items():
        print(label, row["grade"])
    print("真实 API 尝试", report["api_attempts"], "次。", report["stop"])
    return int(bool(report["stop"]))


def cli():
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, TypeError, EOFError, RuntimeError):
        sys.exit("未完成。请核对清单、版本、终端和批次是否已使用。不会自动重试。")


if __name__ == "__main__":
    cli()
