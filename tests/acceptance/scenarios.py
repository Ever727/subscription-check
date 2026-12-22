"""Closed catalog of synthetic inputs for local rehearsal and paid acceptance."""

import json

from agent import demo
from agent.budget import Budget, BudgetExceeded, MAX_CALLS, MAX_TOKENS
from agent.runtime import run_turn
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

    def _plan(self, stage, messages, tools):
        if (self._prior_tokens + self.total_tokens >= self._limits["stop_at_reported_tokens"]
                or self._prior_calls + self.calls >= self._limits["calls"]):
            raise BudgetExceeded("本次费用验收已到整批停发线。")
        return super()._plan(stage, messages, tools)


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
