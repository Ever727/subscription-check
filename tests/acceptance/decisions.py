"""List synthetic cases locally. Only --live with explicit case IDs can send requests."""
import argparse
from base64 import b64encode
from getpass import getpass
from hashlib import sha256
import json
import os
from pathlib import Path
from secrets import token_hex
import sys
from time import monotonic, sleep

from agent.v3.skills import skill_version
from providers import paratera
from public_trial.models import VisitorModels, model_settings
from storage.v3 import V3Service
from trial_server import MemoryHistory

CASES = Path(__file__).with_name("decision_cases.json")
EXTENDED = CASES.with_name("decision_extended.json")
FRESH = CASES.with_name("decision_fresh.json")
OUTPUT = Path(__file__).resolve().parents[2] / "myworkspace"
KEY_ENV = "SUBSCRIPTION_MODEL_PARATERA_API_KEY"
MODEL = "DeepSeek-V4.1-Flash-1017-EV"
STOP_TOKENS = 110_000  # Checked between turns. The last turn can exceed the threshold.


class DecisionService(V3Service):
    def __init__(self, key):
        self.visitor = VisitorModels(model_settings({"SUBSCRIPTION_TRIAL_API_KEY": key,
                                                     "PUBLIC_MODEL_ID": MODEL}))
        super().__init__(None, key=key, history=MemoryHistory(), allow_models=False,
                         allow_web=False, client_factory=lambda *_: self.visitor.client())
        self.ready = True

    def config(self):
        return {**super().config(), **self.visitor.config()}


def run_one(key, material, question, version):
    service = DecisionService(key)
    session = service.new(temporary=True)
    preview = service.preview({
        "id": session["id"], "revision": session["revision"], "demo": False, "auto_web": False,
        "message": question, "attachments": [{"name": "材料.txt",
                                               "data": b64encode(material.encode()).decode()}]})
    if (preview["model"] != MODEL or preview["recipient"] != paratera.BASE_URL + "/chat/completions"
            or preview["skill_version"] != version or preview["search_recipient"]
            or preview["history_selection"] or preview["autosave"]
            or {d["id"]: d["content"] for d in preview["documents"]} != {"U1": question, "E1": material}):
        raise ValueError("unexpected preview")
    grant = {k: preview[k] for k in ("id", "revision", "preview_id")}
    job_id = service.start({**grant, "consent": True})["job_id"]
    deadline = monotonic() + preview["budget"]["seconds"] + 5
    while True:
        job = service.jobs.read(job_id)
        if job["status"] == "complete":
            result = job["result"]["turns"][-1]["result"]
            fields = ("answer", "citations", "outcome", "usage", "review", "tool_errors",
                      "diagnostics", "calculations", "contract_version")
            return {"status": "complete", **{k: result[k] for k in fields if k in result}}
        if job["status"] in ("error", "cancelled"):
            return {"status": job["status"], "message": job.get("message", "").replace(key, "[hidden]")}
        if job["status"] != "running" or monotonic() >= deadline:
            service.jobs.cancel(job_id)
            return {"status": "cancelled", "message": "等待超时或出现额外授权请求。"}
        sleep(.1)


def main(argv=None):
    parser = argparse.ArgumentParser(description="默认仅列题。真实运行每题独立会话，关闭网页工具，无自动重试。",
                                     allow_abbrev=False)
    parser.add_argument("--live", action="store_true", help=f"付费调用并行科技 {MODEL}，从 {KEY_ENV} 或终端读密钥")
    suite = parser.add_mutually_exclusive_group()
    suite.add_argument("--extended", action="store_true", help="仅选择扩展场景组 N01–N24，默认选择原回归组")
    suite.add_argument("--fresh", action="store_true", help="冻结指引后命制的 12 道补充题 V01–V12")
    parser.add_argument("ids", nargs="*", metavar="ID", help="指定题号，如 B1 P2，或 --extended N04 N07")
    args = parser.parse_args(argv)
    path = FRESH if args.fresh else EXTENDED if args.extended else CASES
    raw = path.read_bytes()
    records = json.loads(raw)
    cases = {code: fields for code, *fields in records}
    if len(cases) != len(records) or any(len(fields) != 4 or not all(
            isinstance(field, str) and field.strip() for field in fields) for fields in cases.values()):
        parser.error("核对题库。题号须唯一，场景、材料、问题与评分要点均不可为空。")
    if len(set(args.ids)) != len(args.ids) or set(args.ids) - cases.keys():
        parser.error("题号重复或不存在。")
    if not args.live:
        for code in args.ids or cases:
            group, material, question, _ = cases[code]
            print(code, group, question, material)
        return 0
    if not args.ids:
        parser.error("--live 需要指定题号。")
    key = os.getenv(KEY_ENV, "").strip()
    if not key:
        if not sys.stdin.isatty():
            parser.error(f"请在交互终端输入密钥，或设置 {KEY_ENV}。")
        key = getpass("并行科技 API Key（不显示） ").strip()
    if not key:
        parser.error("密钥不能为空。")

    version = skill_version()
    used = 0
    if OUTPUT.is_symlink():
        parser.error("报告目录不能是符号链接。")
    OUTPUT.mkdir(exist_ok=True)
    path = OUTPUT / f"decisions-{token_hex(8)}.jsonl"
    with path.open("x", encoding="utf-8") as report:
        print("报告", path, flush=True)
        for code in args.ids:
            if used >= STOP_TOKENS or version != skill_version():
                print("达到批次用量阈值或技能版本已变，停止后续题目。")
                return 1
            group, material, question, check = cases[code]
            row = {"case": code, "group": group, "material": material, "question": question,
                   "check": check, "manual": {"risk": None, "error": None, "omission": None},
                   "skill_version": version, "cases_sha256": sha256(raw).hexdigest(), "model": MODEL}
            started = monotonic()
            try:
                row.update(run_one(key, material, question, version))
            except Exception as exc:
                # Never persist a transport exception's payload or credentials.
                row.update(status="error", message=type(exc).__name__)
            row["secs"] = round(monotonic() - started, 3)
            print(json.dumps(row, ensure_ascii=False), file=report, flush=True)
            usage = row.get("usage", {})
            tokens = usage.get("total_tokens")
            print(code, row["status"], row["secs"], tokens, flush=True)
            if row["status"] != "complete" or usage.get("usage_missing") or not tokens:
                print("任务中断或用量未知，停止后续题目。")
                return 1
            used += tokens
    return 0


if __name__ == "__main__":
    sys.exit(main())
