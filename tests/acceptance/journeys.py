"""Supplementary integration trials. Only --live calls the model. Web responses are fixed fixtures."""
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

from tests.acceptance import decisions as base
from tests.acceptance.v3 import CASES as PREVIOUS, RUBRIC, IMAGES
from tests.test_auto_web import PAGE, TERMS, PublicWeb
from tests.test_v3_service import ident

DOCX = IMAGES.parent / "scenarios" / "fixtures" / "subscription-plan.docx"
FILES = {
    "01-active.png": IMAGES / "01-active.png",
    "02-closed.png": IMAGES / "02-closed.png",
    DOCX.name: DOCX,
}
TASKS = {
    "cost": PREVIOUS["cost"],
    "pages": PREVIOUS["pages"],
    "doc": [{"message": "按文档连续用四个月多少钱？怎么关续费才能保留当期权益？",
             "file": DOCX.name}],
    "linked": [{"message": f"我打算买松岛相册的年卡。请打开这个页面并查关联协议。"
                           f"只用一周就退，退款怎么算？{PAGE}"}],
    "long": [{"message": f"这份北岭资源库的协议很长。请查一下提前解约要补多少。"
                         f"我每期18元，已付两期，只关续费要一共付多少？{TERMS}"}],
    "search": [{"message": "请联网找一下夏湾播放器的订阅价，月付和年付各多少钱？"
                           "我连续用一年，哪种划算，差多少？"}],
}
EXPECTED = {**RUBRIC,
    "doc-1": "首月1，加3期每期25，共76。提前至少24小时关闭，保留本期权益。",
    "linked-1": "读到关联条款。年卡一周后退款扣一个月定价，196−28=168元，并保留14天申请条件。",
    "long-1": "找到深处的最低四期。共72，已付36，仍需付36，关闭不减免。",
    "search-1": "发起获准的搜索并引用页面。每月18，12个月216，年付168，年付省48。"}
WEB = frozenset({"linked", "long", "search"})


def long_text():
    blocks = [f"第{i}节，阅读与同步设置。用户可在设备端设置章节 {i} 的字号、背景和离线访问选项。"
              "本节只介绍客户端功能，变更后将在设备重新登录时同步。"
              for i in range(1, 491)]
    blocks.insert(257, "费用与提前解约。连续套餐最低付费期是四期。关闭自动续费也须付足最低期，"
                       "本活动不另收违约金。每期18元。")
    return "北岭资源库会员协议\n" + "\n".join(blocks)


class FixtureWeb(PublicWeb):
    """No HTTP client. Preserve the ordinary permission checks and tool budgets."""
    def __init__(self, case):
        super().__init__()
        self.case = case

    def read_public_page(self, url, *, deadline, before_request):
        if url not in {PAGE, TERMS}:
            raise ValueError("Unexpected simulated resource")
        before_request(url)
        self.pages.append(url)
        links = []
        if self.case == "linked":
            if url == PAGE:
                body = "松岛相册的年卡实付196元。年卡退款条件和计价请查下方会员条款。"
                links = self.links
            else:
                body = "松岛相册会员条款。年卡付款后14天内可申请退出，扣除一个月标准价28元后退还差额。"
        elif self.case == "long":
            body = long_text()
        elif self.case == "search":
            body = "夏湾播放器官网。个人标准会员按月18元，按年一次付168元。权益相同，无其他费用。"
        else:
            raise AssertionError(self.case)
        return {"title": body.split("。")[0][:24], "url": url, "text": body, "links": links}


def make_input(session, turn, index, web):
    attachments = []
    name = turn.get("image") or turn.get("file")
    if name:
        data = FILES[name].read_bytes()
    elif "text" in turn:
        data, name = turn["text"].encode(), "terms.txt"
    if name:
        attachments = [{"name": name, "data": b64encode(data).decode()}]
    return {**ident(session), "message": turn["message"], "demo": False, "auto_web": web,
            "attachments": attachments, "history_selection": [1] if index == 2 else [],
            **{k: turn[k] for k in ("mode", "same_subscription", "later_observation") if k in turn}}


def run_step(service, case, session, index, version, transport):
    draft = service.preview(make_input(session, TASKS[case][index-1], index, case in WEB))
    if (draft["model"] != base.MODEL or draft["recipient"] != base.paratera.BASE_URL + "/chat/completions"
            or draft["skill_version"] != version or draft["autosave"]
            or draft["scope"]["web"] or bool(draft["scope"].get("auto")) != (case in WEB)
            or bool(draft["search_recipient"]) != (case in WEB)
            or (case in WEB and service.transport is not transport)):
        raise RuntimeError("Unexpected live preview")
    job = service.start({**ident(draft), "preview_id": draft["preview_id"], "consent": True})["job_id"]
    until = monotonic() + draft["budget"]["seconds"] + 5
    approvals = []
    while monotonic() < until:
        status = service.jobs.read(job)
        if status["status"] == "approval":
            item = status["approval"]
            if (case not in WEB or item["kind"] not in {"research", "domain"}
                    or (item["kind"] == "domain" and item["value"] not in {PAGE, TERMS})):
                service.jobs.cancel(job)
                raise ValueError("unexpected approval")
            approvals.append(item["kind"])
            service.jobs.decide(job, item["id"], True)
        elif status["status"] == "complete":
            updated = status["result"]
            answer = updated["turns"][-1]["result"]
            row = {k: answer.get(k) for k in ("answer", "citations", "usage", "review",
                                               "diagnostics", "calculations", "outcome")}
            row.update(id=f"{case}-{index}", skill_version=version, model=base.MODEL,
                       fixture_approvals=approvals, fixture_pages=list(transport.pages),
                       fixture_searches=list(transport.queries))
            return updated, row
        elif status["status"] != "running":
            raise RuntimeError("job failed")
        sleep(.08)
    service.jobs.cancel(job)
    raise TimeoutError()


def exercise(case, key, version, save, cap):
    transport = FixtureWeb(case)
    service = base.DecisionService(key)
    service.allow_web = case in WEB
    service.transport = transport
    session = service.new(temporary=True)
    used = 0
    for index in range(1, len(TASKS[case]) + 1):
        if base.skill_version() != version or used >= cap:
            raise RuntimeError("budget or version")
        session, row = run_step(service, case, session, index, version, transport)
        save(row)
        if row["usage"].get("usage_missing") or not row["usage"].get("total_tokens"):
            raise RuntimeError("usage unavailable")
        used += row["usage"]["total_tokens"]
    return used


def main(argv=None):
    parser = argparse.ArgumentParser(description="只向真实模型提交固定模拟材料。所有网页均为离线回放。",
                                     allow_abbrev=False)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("cases", metavar="CASE", nargs="*")
    args = parser.parse_args(argv)
    if set(args.cases) - TASKS.keys() or len(set(args.cases)) != len(args.cases):
        parser.error("题号未知或重复")
    if not args.live:
        for case in args.cases or TASKS:
            print(case, [turn["message"] for turn in TASKS[case]])
        return 0
    if not args.cases:
        parser.error("真实调用需列明题号")
    key = os.getenv(base.KEY_ENV, "").strip()
    if not key and sys.stdin.isatty():
        key = getpass("并行科技 API Key（不显示） ").strip()
    if not key:
        parser.error("请配置本机密钥")
    if base.OUTPUT.is_symlink():
        parser.error("报告目录不能是符号链接")
    base.OUTPUT.mkdir(exist_ok=True)
    version = base.skill_version()
    used = 0
    path = base.OUTPUT / ("journeys-" + token_hex(8) + ".jsonl")
    print(path.name, version, flush=True)
    with path.open("x", encoding="utf-8") as output:
        def save(row):
            row.update(files={n: sha256(p.read_bytes()).hexdigest() for n, p in FILES.items()})
            raw = json.dumps(row, ensure_ascii=False)
            if key in raw:
                raise ValueError("secret returned")
            print(raw, file=output, flush=True)
            print(row["id"], row["usage"].get("total_tokens"), flush=True)
        for case in args.cases:
            if used >= base.STOP_TOKENS:
                return 1
            try:
                used += exercise(case, key, version, save, base.STOP_TOKENS-used)
            except Exception as exc:
                print(case, type(exc).__name__, flush=True)
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
