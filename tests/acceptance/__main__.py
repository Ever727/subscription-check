"""Run with `python -m tests.acceptance`; no paid calls without an approved plan."""
import argparse
from getpass import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from tests.acceptance.cases import select_cases
from tests.acceptance.runner import ROOT, build_plan, claim_plan, images_for, new_directory, prepare_continuation, run_batch, save_plan, validate_plan
from model_profiles import read_profile


def selection(parser, default):
    parser.add_argument("--suite", choices=("smoke", "development", "frozen", "all"), default=default)
    parser.add_argument("--cases", help="仅执行指定用例，例如 01A,03A,05A,06A（覆盖 suite 选择）")


def main(argv=None):
    parser = argparse.ArgumentParser(description="订阅退出批次验收。默认免费；真实 API 先生成并确认计划。")
    commands = parser.add_subparsers(dest="command")
    offline = commands.add_parser("offline", help="免费回归与固定响应流程回放，不联网")
    selection(offline, "development")
    offline.add_argument("--skip-unit-tests", action="store_true", help="仅重跑流程回放；报告明确标记未跑回归")
    plan_parser = commands.add_parser("plan", help="生成可审阅的材料和调用上限，不调用模型")
    selection(plan_parser, "smoke")
    plan_parser.add_argument("--base-url", default="https://api.deepseek.com")
    plan_parser.add_argument("--model", default="deepseek-flash")
    plan_parser.add_argument("--protocol", choices=("chat", "responses"), default="chat")
    plan_parser.add_argument("--max-output-tokens", type=int, default=6000)
    plan_parser.add_argument("--reasoning", choices=("none", "low", "medium", "high", "xhigh"), default="",
                             help="明确选择思考设置；省略时使用服务商默认值，并记录在计划中")
    plan_parser.add_argument("--max-calls", type=int)
    plan_parser.add_argument("--max-total-tokens", type=int, default=100000)
    plan_parser.add_argument("--timeout", type=int, default=85)
    continuation_parser = commands.add_parser("continue-plan", help="离线复核历史响应，生成仅调用剩余轮次的新计划")
    continuation_parser.add_argument("report", type=Path)
    continuation_parser.add_argument("--case", required=True, help="报告里尚未完成的单个多轮用例，如 06A")
    live = commands.add_parser("live", help="仅执行已确认的计划；会产生真实 API 费用")
    live.add_argument("plan", type=Path)
    live.add_argument("--approve", required=True, help="填写 plan 命令输出的批次确认标识")
    live.add_argument("--key-env", help="可选：读取指定的 SUBSCRIPTION_MODEL_ 前缀环境变量；否则隐藏输入一次密钥")
    args = parser.parse_args(argv if argv is not None else (sys.argv[1:] or ["offline"]))
    try:
        if args.command == "continue-plan":
            directory = new_directory("continuation-plan")
            plan = prepare_continuation(args.report, args.case, directory)
            print(f'准备完成，未调用 API：回放 {plan["planned_replay_turns"]} 轮历史响应，仅补测 {plan["planned_api_calls"]} 轮。')
            print("请先核对完整待发内容：" + str(directory / "plan.html"))
            print(f'python -m tests.acceptance live "{directory / "plan.json"}" --approve {plan["approval"]}')
            return 0
        if args.command in ("offline", "plan"):
            cases = select_cases(args.suite, args.cases)
        if args.command == "plan":
            plan, images = build_plan(cases, base_url=args.base_url, model=args.model, protocol=args.protocol,
                max_output_tokens=args.max_output_tokens, max_calls=args.max_calls,
                max_total_tokens=args.max_total_tokens, timeout=args.timeout, reasoning=args.reasoning)
            directory = new_directory("plan")
            save_plan(plan, images, directory)
            print(f'尚未调用 API。计划：{len(cases)} 个用例 / {plan["planned_turns"]} 轮 / 至多 {plan["limits"]["max_calls"]} 次调用。')
            print("请先打开并核对：" + str(directory / "plan.html"))
            print("确认后可执行（密钥另行隐藏输入一次）：")
            print(f'python -m tests.acceptance live "{directory / "plan.json"}" --approve {plan["approval"]}')
            return 0
        if args.command == "offline":
            directory = new_directory("offline")
            unit_tests = {"status": "not_run"}
            if not args.skip_unit_tests:
                print("正在执行免费回归测试；不会使用密钥。", flush=True)
                try:
                    with (directory / "unit-tests.log").open("w", encoding="utf-8") as log:
                        result = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"], cwd=ROOT,
                            stdout=log, stderr=subprocess.STDOUT, env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=180)
                    unit_tests = {"status": "passed" if result.returncode == 0 else "failed", "exit_code": result.returncode, "log": "unit-tests.log"}
                except subprocess.TimeoutExpired:
                    unit_tests = {"status": "failed", "reason": "免费回归超过 180 秒，已停止", "log": "unit-tests.log"}
                print("免费回归：" + unit_tests["status"], flush=True)
            profile = read_profile({"model": "fixed-fixture-no-network", "base_url": "http://127.0.0.1:1/never-called",
                                    "protocol": "chat", "auth": "none", "images": True}, "acceptance")
            report = run_batch(cases, images_for(cases), profile, directory, unit_tests=unit_tests)
            passed = report["passed"] and unit_tests["status"] != "failed"
        elif args.command == "live":
            plan = json.loads(args.plan.read_text(encoding="utf-8"))
            # Validate everything before obtaining a secret or constructing any network client.
            cases, images, profile = validate_plan(plan, args.approve)
            print(f'批次：{len(cases)} 个用例 / {plan["planned_turns"]} 轮。接收方：{profile.endpoint}；模型：{profile.model}。')
            if plan.get("continuation"):
                print(f'其中 {plan["planned_replay_turns"]} 轮使用历史响应，新增 API 调用最多 {plan["limits"]["max_calls"]} 次。')
            if args.key_env:
                if not re.fullmatch(r"SUBSCRIPTION_MODEL_[A-Z0-9_]{1,48}", args.key_env):
                    raise ValueError("密钥环境变量必须以 SUBSCRIPTION_MODEL_ 开头。")
                key = os.environ.get(args.key_env, "").strip()
            else:
                if not sys.stdin.isatty():
                    raise ValueError("请在交互终端隐藏输入密钥，或使用 --key-env；不要把密钥写入命令、材料或计划。")
                key = getpass("API Key（不显示，不写入报告）：").strip()
            if not key or len(key) > 2048 or not key.isascii() or any(c.isspace() for c in key):
                raise ValueError("未获得有效密钥；没有调用模型。")
            claim_plan(plan["approval"])
            directory = new_directory("live")
            save_plan(plan, images, directory)
            report = run_batch(cases, images, profile, directory, mode="live", key=key, limits=plan["limits"],
                               continuation=plan.get("continuation"))
            passed = report["passed"]
        else:
            parser.print_help()
            return 0
        print("报告：" + str(directory / "report.html"))
        label = "真实 API 调用尝试" if report["mode"] == "live" else "固定响应回放（外部 API 0 次）"
        print(f'完成：{sum(c["status"] == "passed" for c in report["cases"])}/{len(cases)} 个用例通过；{label} {len(report["calls"])} 次。')
        return 0 if passed else 1
    except KeyboardInterrupt:
        print("已停止，未自动重试。", file=sys.stderr)
        return 130
    except (ValueError, OSError, KeyError, TypeError) as error:
        # Input errors only. Runtime provider errors are recorded by run_batch with a redacted report.
        print("未开始批次：" + (str(error) if isinstance(error, ValueError) else type(error).__name__), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
