"""V2.4 characterization with synthetic stimuli. Differences are *not* passes."""
import json

from agent.budget import Budget
from agent.demo import reply
from agent.runtime import run_turn

from .scenarios import FakeClock, NoWeb, ScriptedTransport


def _material(text, kind="text"):
    return {"label": "合成条款", "kind": kind, "content": text}


def _review(*ids, missing=(), reject=()):
    return reply({"verdicts": [{"id": key, "verdict": "INSUFFICIENT" if key in reject else "SUPPORTED"}
                               for key in ids], "missing": list(missing), "retry": False})


def _run(message, materials, *steps, history=(), mode="normal", budget=None):
    wire = ScriptedTransport(*steps)
    result = run_turn(client=wire.client_factory(), budget=budget or Budget(clock=FakeClock()),
                      scope={"web": False}, transport=NoWeb(), billing=True,
                      message=message, materials=materials, history=history, mode=mode)
    if (result["usage"]["calls"] != len(steps) or result["usage"]["usage_missing"]
            or result["usage"]["web"] != dict(search=0, read=0, http=0)):
        raise AssertionError("unexpected script path")
    return result, wire.sent


def _observation(body):
    last = next(m for m in reversed(body["messages"]) if m["role"] == "tool")
    return json.loads(last["content"])


def _row(case, at, result, actual, expected, **details):
    return {"case": case, "checkpoint": at, "actual": actual, "expected": expected,
            "difference": actual != expected, "visible_answer": result["answer"],
            "calls": result["usage"]["calls"], "diagnostics": result["diagnostics"], **details}


def _flat(scope="无其他费用。"):
    return dict(goal="period_cost", currency="CNY", horizon="h",
                refs={"h": dict(id="E1", quote="连续使用4个月"),
                      "rate": dict(id="E2", quote="每月19元"),
                      "scope": dict(id="E2", quote=scope)},
                charges=[dict(kind="recurring", basis="month", stages=[dict(price="rate")])],
                coverage_refs=["scope"])


def _fee(case, *, text="甲套餐每月19元。无其他费用。", scope="无其他费用。",
         extra="", missing=(), reject=(), expected="total", check_candidate=False):
    # All variations keep the same call schedule. The amount of the monthly
    # line can equal the grand total, so compare the role, not the currency string.
    result, sent = _run("我要用甲套餐，连续使用4个月。算总额。" + extra, [_material(text)],
                        reply(tool="list_evidence", args={}),
                        reply(tool="calculate_plan", args=_flat(scope), number=2),
                        reply(tool="submit_answer", args=dict(plan_id="P1", claims=[], gaps=[]), number=3),
                        _review("C1", "C2", missing=missing, reject=reject))
    proposed = _observation(sent[2])["rows"][-1]["role"]
    visible = result["claims"][-1]["calculation"]["billing"]["role"]
    return _row(case, "billing._check_coverage" if check_candidate else "reviewer._check_dependencies",
                result, proposed if check_candidate else visible, expected,
                proposed=proposed, published=visible, review_missing=list(missing))


def _history():
    history = [dict(message="我要连续使用4个月，费用多少？", mode="normal", materials=[])]
    args = _flat()
    args["refs"]["h"]["id"] = "E3"
    result, sent = _run("同一套餐，补上价格，请接着算。", [_material("甲套餐每月19元。无其他费用。")],
                        reply(tool="calculate_plan", args=args),
                        reply({"claims": [], "gaps": ["duration"]}), _review("G1"), history=history)
    return _row("authorized_duration", "plan_inputs.normalize_plan", result,
                _observation(sent[1]).get("code", "accepted"), "accepted")


def _contract(kind):
    terms = "合同约定剩余两期仍须缴费。"
    # Image bytes are inert. The model's excerpt is scripted, not an OCR check.
    contract = _material("data:image/png;base64,AA==", kind) if kind == "image" else _material(terms)
    history = [dict(message="合同内容", mode="normal", materials=[contract])]
    ref = dict(id="E4", quote=terms)
    if kind == "image":
        ref["region"] = "合同第一条"
    draft = reply({"claims": [{"text": terms, "refs": [ref]}], "gaps": []})
    steps = ([reply({"claims": [], "gaps": ["terms"]}), _review("G1")] if kind == "image"
             else [_review("C1")])
    result, sent = _run("这是同一订阅的操作后页面，已欠款项还需支付吗？", [_material("已关闭")],
                        draft, *steps, history=history, mode="after")
    cause = json.loads(sent[1]["messages"][-1]["content"])["problems"][0]["issue"] if kind == "image" else None
    return _row("contract_" + kind, "ledger.prior_observation", result,
                terms in result["answer"], True, rejection=cause)


def _repair():
    # Isolate the budget decision from historical duration and cross-page
    # applicability. All evidence is on one page. Only the range quote is omitted.
    args = dict(goal="period_cost", currency="CNY", horizon="use",
                refs={"use": dict(id="E1", quote="连续使用8个月"),
                      "intro": dict(id="E2", quote="起始阶段持续3个月"),
                      "low": dict(id="E2", quote="每月16元"), "rate": dict(id="E2", quote="之后每月27元")},
                charges=[dict(kind="recurring", basis="month",
                              stages=[dict(price="low", duration_ref="intro"), dict(price="rate")])])
    class ProbeBudget(Budget):
        def can_investigate(self, messages, tools=()):
            allowed = super().can_investigate(messages, tools)
            if self.calls == 4:
                self.investigate = allowed
                self.draft = self.can_finish(messages)
            return allowed

    budget = ProbeBudget(clock=FakeClock())
    result, sent = _run("我准备连续使用8个月。请按这份月付方案算出两段费用和总额。",
                        [_material("起始阶段持续3个月，每月16元。之后每月27元。无其他费用。")],
                        reply(tool="list_evidence", args={}),
                        reply(tool="calculate_plan", args=args, number=2),
                        reply(tool="submit_answer", args=dict(plan_id="P1", claims=[], gaps=[]), number=3),
                        _review("C1", "C2", "C3", missing=["漏了合计，未绑定收费范围"]), budget=budget)
    return _row("repair_after_four", "runtime.Turn.audit", result,
                result["claims"][-1]["calculation"]["billing"]["role"], "total",
                reminder=_observation(sent[2]).get("check_coverage"),
                can_draft=budget.draft, can_investigate=budget.investigate,
                values=[c["calculation"]["value"] for c in result["claims"]])


def characterize():
    rows = [
        _fee("complete"),
        _fee("unrelated", extra="另外，收藏会保留吗？", missing=["漏答收藏保留问题"]),
        _fee("mandatory", text="甲套餐每月19元。另收一次性服务费4元。无其他费用。",
             missing=["漏算一次性4元服务费"], expected="line"),
        _history(), _contract("text"), _contract("image"),
        _fee("equivalent", text="甲套餐每月19元。上述款项已包含本次订单全部应付款。",
             scope="上述款项已包含本次订单全部应付款。", check_candidate=True),
        _fee("other_plan", text="甲套餐每月19元。另页附加项待核对。乙套餐无其他费用。",
             reject=["C2"], expected="subtotal", check_candidate=True),
        _repair(),
    ]
    return {"mode": "offline_characterization", "contract": "v2.4", "external_calls": 0,
            "differences": [row["case"] for row in rows if row["difference"]], "observations": rows}


if __name__ == "__main__":
    print(json.dumps(characterize(), ensure_ascii=False, indent=2))
