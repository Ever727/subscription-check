"""Closed catalog of synthetic inputs for local rehearsal and paid acceptance."""

import json

from agent import demo
from agent.runtime import run_turn
from storage.history import history_for


DEFAULT = ("A", "B")
PRESETS = {"A": ("A",), "B": ("B",), "C": ("C",), "E": ("E",), "G": ("G",), "I": ("I1", "I2")}
ALLOWED = (DEFAULT, *PRESETS.values())
TEXT_CASES = frozenset(case for preset in PRESETS.values() for case in preset) - set(DEFAULT)


class TraceError(RuntimeError):
    """Fail closed without copying the offending data to the report."""


def grader(case):
    if case in DEFAULT:
        return demo
    if case in ("C", "I1", "I2"):
        from . import cost_cases
        return cost_cases
    if case in ("E", "G"):
        from . import evidence_cases
        return evidence_cases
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
            records.append({k: trace[k] for k in ("id", "expression", "value", "display_unit", "turn")} | {
                "inputs": {key: {k: v for k, v in row.items() if k in ("id", "value", "unit", "turn")}
                           for key, row in trace["inputs"].items()}})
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
    if case == "I2" and previous is not None:
        # Rebuild the same context as the app, never feed the previous answer to the next turn.
        turn = {**case_input("I1"), "demo": False, "result": previous}
        mode, history = history_for([turn], inputs["scope"], inputs["mode"], False, True)
        if (mode, history) != (inputs["mode"], inputs["history"]):
            raise TraceError("history_diverged")
        inputs.update(mode=mode, history=history)
    if client is None:
        client = ScriptedClient(case)
    result = run_turn(client=client, transport=NoWeb(), **inputs, **callbacks)
    result["checks"] = score(result, case)
    return result
