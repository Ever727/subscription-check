"""Closed catalog of synthetic inputs for local rehearsal and paid acceptance."""

from copy import deepcopy
import json
from threading import Event

from agent import demo
from agent.budget import Budget, BudgetExceeded, MAX_CALLS, MAX_TOKENS
from agent.runtime import run_turn
from providers import deepseek
from storage.history import history_for


DEFAULT = ("A", "B")
BILLING = ("C6", "C2", "F1", "F2")
CORRECTIONS = {"I2": "I1", "F2": "F1"}
PRESETS = {"A": ("A",), "B": ("B",), "C": ("C",), "E": ("E",), "G": ("G",), "I": ("I1", "I2"),
           "billing": BILLING}
ALLOWED = (DEFAULT, *PRESETS.values())
TEXT_CASES = frozenset(case for preset in PRESETS.values() for case in preset) - set(DEFAULT)


class TraceError(RuntimeError):
    """Fail closed without copying the offending data to the report."""


def batch_limits(cases):
    return {"calls": MAX_CALLS * len(cases),
            "stop_at_reported_tokens": MAX_TOKENS if tuple(cases) == BILLING else MAX_TOKENS * len(cases)}


class BillingBudget(Budget):
    """Allow each turn its own reserves, but check the shared stop line before every request."""
    def __init__(self, prior_tokens, prior_calls, **kwargs):
        super().__init__(**kwargs)
        self._prior_tokens = prior_tokens
        self._prior_calls = prior_calls
        self._limits = batch_limits(BILLING)

    def _plan(self, stage, messages, tools, *, review_messages=None):
        if (self._prior_tokens + self.total_tokens >= self._limits["stop_at_reported_tokens"]
                or self._prior_calls + self.calls >= self._limits["calls"]):
            raise BudgetExceeded("本次费用验收已到整批停发线。", "batch_limit")
        return super()._plan(stage, messages, tools, review_messages=review_messages)


def grader(case):
    if case in DEFAULT:
        return demo
    if case in ("C", "I1", "I2"):
        from . import cost_cases
        return cost_cases
    if case in ("E", "G"):
        from . import evidence_cases
        return evidence_cases
    if case in BILLING:
        from . import billing_cases
        return billing_cases
    raise ValueError("未知受控案例")


def case_input(case):
    if case in DEFAULT:
        return demo.case_input()
    return grader(case).case_input(case)


def manifest_input(cases):
    if cases[0] in DEFAULT:
        return demo.case_input()
    return {case: case_input(case) for case in cases}


def pages(case):
    return demo.pages(case) if case in DEFAULT else {}


def routes(case):
    return demo.routes(case) if case in DEFAULT else {}


def calculations(claims):
    records = []
    for claim in claims:
        if "calculation" in claim:
            trace = claim["calculation"]
            record = {k: trace[k] for k in ("id", "expression", "value", "display_unit", "turn")} | {
                "inputs": {key: {k: v for k, v in row.items() if k in ("id", "value", "unit", "turn")}
                           for key, row in trace["inputs"].items()}}
            if "billing" in trace:
                # Report only reviewed, published rows, never the pending plan or the raw user context.
                fields = ("plan_id", "line_id", "role", "label", "period", "quantity", "unit_price",
                          "depends_on", "condition", "derivation", "start", "end", "cycles", "units", "factors",
                          "price_key", "event_inferred")
                record["billing"] = {k: trace["billing"][k] for k in fields if k in trace["billing"]}
                if "price_ref" in trace["billing"]:
                    record["billing"]["price_ref"] = {k: v for k, v in trace["billing"]["price_ref"].items()
                                                       if k in ("id", "field", "offset", "version", "turn")}
            records.append(record)
    return records


class NoWeb:
    """Fail even if a future tool inadvertently bypasses scope.web=False."""
    controlled = True
    __slots__ = ()

    def search_public_web(self, *args, **kwargs):
        raise TraceError("unexpected_web_transport")

    read_public_page = search_public_web


class FakeClock:
    """Shared monotonic time for deterministic service and budget checks."""
    def __init__(self):
        self.seconds = 0

    def __call__(self):
        return self.seconds

    def advance(self, seconds):
        if seconds < 0:
            raise ValueError("clock cannot go backwards")
        self.seconds += seconds


class ScriptedTransport:
    """Exercise the actual provider adapter without a credential or network.

    Request bodies are copied only in memory for privacy assertions. The
    transcript must never be passed to a report or a normal diagnostic sink.
    """
    def __init__(self, *steps):
        self.steps = iter(steps)
        self.sent = []
        self.holds = {}

    def hold(self, number):
        self.holds[number] = (Event(), Event())
        return self.holds[number]

    def client_factory(self, demo=False, key=None):
        if demo:
            raise TraceError("unexpected_demo")
        return deepseek.DeepSeek(deepseek.create_connection("synthetic"), transport=self)

    def __call__(self, url, body, *, timeout):
        if url != deepseek.BASE_URL + "/chat/completions" or body["model"] != deepseek.MODEL:
            raise TraceError("unexpected_endpoint")
        if any(t["function"]["name"] in {"search_web", "request_search", "read_webpage"}
               for t in body.get("tools", ())):
            raise TraceError("unexpected_web_tool")
        self.sent.append(deepcopy(body))
        number = len(self.sent)
        if number in self.holds:
            entered, release = self.holds[number]
            entered.set()
            if not release.wait(5):
                raise TraceError("test_hold_timeout")
        step = next(self.steps, None)
        if step is None:
            raise TraceError("script_exhausted")
        if isinstance(step, Exception):
            raise step
        return deepcopy(step)


class ScriptedClient:
    def __init__(self, case):
        self.steps = iter(grader(case).script(case))

    def complete(self, messages, *, tools, max_tokens, timeout, json_mode=False):
        if json_mode:
            try:
                packet = json.loads(messages[-1]["content"])
            except json.JSONDecodeError:
                packet = {}
            if "candidates" in packet:
                return demo.reply({
                    "verdicts": [{"id": item["id"], "verdict": "CONDITIONAL"
                                  if item.get("calculation", {}).get("assumptions") else "SUPPORTED"}
                                 for item in packet["candidates"]],
                    "missing": [], "retry": False,
                })
        step = next(self.steps, None)
        if step is None:
            raise TraceError("script_exhausted")
        return step


def task_branches():
    """Closed synthetic scripts. Branches start by replaying a fresh shared prefix."""
    photos = "云盘降级后已有照片继续保留。"
    uploads = "云盘降级后空间超额时暂停上传。"
    books = "书库订阅到期后停止新借阅。"

    def turn(prompt, material, questions, answers, *, mode="normal", history=(), waiting=False):
        targets = (["Q1", "Q2"] if history else [f"new.{i+1}" for i in range(len(questions))])
        draft = {"targets": targets, "claims": [], "gaps": []}
        if questions:
            draft["new_questions"] = [{"intent": q, "anchors": [{"id": "E1", "quote": q}]} for q in questions]
        review = {"decisions": [], "coverage": [], "issues": []}
        for i, (source, text) in enumerate(answers, 1):
            if source is not None:
                draft["claims"].append({"targets": [targets[i-1]], "text": text,
                                        "refs": [{"id": source, "quote": text}]})
            review["decisions"].append({"id": f"C{i}", "verdict": "SUPPORTED"})
            review["coverage"].append({"target": f"Q{i}", "state": "answered", "by": [f"C{i}"]})
        if waiting:
            draft["gaps"].append({"targets": [targets[-1]], "field": "terms", "need": "超额时的上传规则"})
            review["decisions"].append({"id": "G1", "verdict": "SUPPORTED"})
            review["coverage"].append({"target": "Q2", "state": "waiting", "by": ["G1"]})
            review["issues"].append({"code": "missing_source", "targets": ["Q2"], "affected": ["G1"],
                                     "sources": [], "next": "ask_user"})
        return {"message": prompt, "material": material, "history_selection": list(history),
                "mode": mode, "proposal": draft, "review": review}

    start = turn("云盘降级后已有照片还在吗？超额能上传吗？", photos,
                 ["已有照片还在吗", "超额能上传吗"], [("E2", photos)], waiting=True)
    supplement = turn("同一套餐，补充上传规则。", uploads, [],
                      [(None, photos), ("E2", uploads)], history=[1])
    # The model only submits the new answer. The server must locate the first
    # passage in selected material and include it in the independent review.
    supplement["proposal"]["targets"] = ["Q2"]
    switch = turn("换到书库订阅。到期能借书吗？", books, ["到期能借书吗"], [("E2", books)], mode="switch")
    return {"supplement": [start, supplement], "switch": [deepcopy(start), switch]}


def score(result, case):
    usage, telemetry = result["usage"], result["telemetry"]
    claims = result["claims"]
    return {
        **grader(case).score(result, case),
        "no_external_web": (usage["web"] == {"search": 0, "read": 0, "http": 0}
                            and telemetry["http_sent"] == telemetry["http_received"] == 0
                            and not result["state"]["sources"]),
        "reviewed": (result["review_complete"] is True and bool(claims)
                     and all(c.get("verdict") in ("SUPPORTED", "CONDITIONAL") for c in claims)
                     and usage["usage_missing"] is False and usage["calls"] > 0 and usage["total_tokens"] > 0),
        "published": result["answer"].split() == " ".join([c["text"] for c in claims] + result["gaps"]).split(),
    }


def run_case(case, *, client=None, previous=None, **callbacks):
    if case in DEFAULT:
        return demo.run_case(client if client is not None else demo.DemoClient(), case, **callbacks)
    inputs = case_input(case)
    if case == "F2" and previous is None:
        raise TraceError("incomplete_history")
    if case in CORRECTIONS and previous is not None:
        # Rebuild the same context as the app, never feed the previous answer to the next turn.
        turn = {**case_input(CORRECTIONS[case]), "demo": False, "result": previous}
        mode, history = history_for([turn], inputs["scope"], inputs["mode"], False, True)
        if (mode, history) != (inputs["mode"], inputs["history"]):
            raise TraceError("history_diverged")
        inputs.update(mode=mode, history=history)
    if client is None:
        client = ScriptedClient(case)
    if case in BILLING:
        callbacks["billing"] = True
    result = run_turn(client=client, transport=NoWeb(), **inputs, **callbacks)
    result["checks"] = score(result, case)
    return result
