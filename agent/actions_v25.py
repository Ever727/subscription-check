"""V2.5 task metadata is resolved locally, before any operation or outbound call."""
from uuid import uuid4

from .task_evidence import location
from .tools import (BILLING_GAPS, FINAL, REF, STR, Invalid, Tools, array, decode, enum, obj, validate)

LOCATOR = obj({**REF["properties"], "offset": {"type": "integer"}}, ["id", "quote"])
TARGETS = array(STR)
CLAIM = obj({"targets": TARGETS, "text": STR, "refs": array(LOCATOR)}, ["targets", "text", "refs"])
GAP = obj({"targets": TARGETS, "need": STR, "field": enum(BILLING_GAPS)}, ["targets", "need", "field"])
QUESTION = obj({"intent": STR, "anchors": array(LOCATOR)}, ["intent", "anchors"])
WITHDRAW = obj({"target": STR, "anchors": array(LOCATOR)}, ["target", "anchors"])
FACT = obj({"op": enum(["add", "replace", "suspend", "withdraw"]), "fact": STR,
            "refs": array(LOCATOR), "subject": STR, "attribute": STR, "value": STR,
            "reason": STR, "role": enum(["choice", "policy", "assumption", "observation", "correction"])},
           ["op", "refs"])
META = {"targets": TARGETS, "new_questions": array(QUESTION), "fact_changes": array(FACT),
        "withdraw_questions": array(WITHDRAW)}
SUBJECTS = {"本人", "用户", "付款人", "受邀成员", "订阅", "账户", "团队", "套餐"}
ATTRIBUTES = {"期间", "使用期限", "数量", "渠道", "身份", "续订", "续费状态", "权益", "付款义务", "单价"}


def _user_anchors(ledger, refs, *, current=False):
    if not 1 <= len(refs) <= 10:
        raise Invalid("missing_anchor")
    anchors = []
    for ref in refs:
        cite = ledger.citation(ref)
        if cite["kind"] != "user" or current and cite["historical"]:
            raise Invalid("wrong_anchor")
        anchors.append({k: cite[k] for k in ("id", "quote", "offset")})
    return anchors


class TaskActions:
    """Keep provisional IDs in a working copy until the entire batch is valid."""
    def __init__(self, ledger, task):
        self.ledger, self.task = ledger, task
        self.questions = []
        for q in task["questions"]:
            anchors = [ledger.resolve(a) for a in q["anchors"]]
            self.questions.append({**q, "anchors": _user_anchors(ledger, anchors)})
        self.withdrawals = []
        self.changes = []
        self.plan_targets = []

    def begin(self):
        self.proposed = list(self.questions)
        self.added = {}
        self.pending_changes = []
        self.pending_withdrawals = []
        self.pending_plan = None

    def accept(self):
        self.questions = self.proposed
        self.changes.extend(self.pending_changes)
        self.withdrawals.extend(self.pending_withdrawals)
        if self.pending_plan is not None:
            self.plan_targets = self.pending_plan

    def _targets(self, targets):
        known = {q["id"] for q in self.proposed}
        mapped = [self.added.get(k, k) for k in targets]
        if not set(mapped) <= known or len(set(mapped)) != len(mapped):
            raise Invalid("invalid_target", "targets", known)
        return mapped

    def _fact(self, item):
        op = item["op"]
        cites = [self.ledger.citation(r) for r in item["refs"]]
        if not cites or not any(not c["historical"] for c in cites):
            raise Invalid("missing_binding")
        prior = {f["id"]: f for f in self.task["facts"]}
        change = {"op": op, "refs": [location(c) for c in cites]}
        if op != "add":
            if item.get("fact") not in prior:
                raise Invalid("stale_reference")
            old = prior[item["fact"]]
            change["fact"] = old["fact_id"]
            if old["role"] == "choice" and not any(c["kind"] == "user" and not c["historical"] for c in cites):
                raise Invalid("wrong_anchor")
            if any(v.get("fact") == change["fact"] for v in self.changes + self.pending_changes):
                raise Invalid("duplicate_field")
        if op in ("replace", "add"):
            keys = {"role", "subject", "attribute", "value"}
            if not keys <= item.keys() or not any(item["value"] in c["quote"] for c in cites):
                raise Invalid("missing_binding")
            # Free text cannot silently copy data from a different source into
            # the next authorized view. Require a known role or literal text.
            for field, vocabulary in (("subject", SUBJECTS), ("attribute", ATTRIBUTES)):
                if item[field] not in vocabulary and not any(
                        item[field] in c["quote"] and c["kind"] != "image" for c in cites):
                    raise Invalid("missing_binding", field)
            if item["role"] in ("choice", "assumption", "correction"):
                kind = "correction" if item["role"] == "correction" else "user"
                if not any(c["kind"] == kind and not c["historical"] and item["value"] in c["quote"] for c in cites):
                    raise Invalid("wrong_anchor")
            if op == "replace":
                if any(item[k] != old[k] for k in ("subject", "attribute", "role")):
                    raise Invalid("wrong_applicability")
                change["confirmed_later"] = self.task.get("later_observation", False) and not any(
                    c["historical"] for c in cites)
            change["new"] = {**{k: item[k] for k in keys}, "fact_id": uuid4().hex,
                             "scope": self.task["task_id"], "refs": change["refs"], "validity": "pending"}
        return change

    def extract(self, name, args, first):
        meta = {k: args.pop(k) for k in META if k in args}
        if not first and meta.keys() - {"targets"}:
            raise Invalid("mixed_updates")
        for n, q in enumerate(meta.get("new_questions", []), 1):
            anchors = _user_anchors(self.ledger, q["anchors"])
            if any(existing["anchors"] == anchors for existing in self.proposed):
                raise Invalid("duplicate_question")
            key = f"Q{len(self.proposed)+1}"
            self.proposed.append({"id": key, "question_id": uuid4().hex,
                                  "intent": q["intent"], "anchors": anchors})
            self.added[f"new.{n}"] = key
        self.selected = self._targets(meta.get("targets", []))
        for change in meta.get("fact_changes", []):
            self.pending_changes.append(self._fact(change))
        for row in meta.get("withdraw_questions", []):
            if name != "submit_answer":
                raise Invalid("review_required")
            self.pending_withdrawals.append({"target": self._targets([row["target"]])[0],
                                             "anchors": _user_anchors(self.ledger, row["anchors"], current=True)})
        if name not in FINAL and name != "calculate_plan":
            return
        if not self.selected:
            raise Invalid("missing_target")
        if name == "calculate_plan":
            if len(self.selected) != 1 or args.get("output") == "fees_only" and len(self.proposed) != 1:
                raise Invalid("mixed_plan")
            self.pending_plan = self.selected
        if name == "ask_user" and (len(self.proposed) != 1 or self.plan_targets):
            raise Invalid("review_required")
        if name == "submit_answer":
            for row in args["claims"] + args["gaps"]:
                row["targets"] = self._targets(row["targets"])
                if not row["targets"] or not set(row["targets"]) <= set(self.selected):
                    raise Invalid("invalid_target")
            if not set(self.plan_targets) <= set(self.selected):
                raise Invalid("invalid_target")
            if not (args["claims"] or args["gaps"] or args.get("plan_id")):
                raise Invalid("empty_draft")


class TaskTools(Tools):
    def __init__(self, ledger, task, *args):
        self.task = TaskActions(ledger, task)
        self.scope_refs = []
        self.plan_snapshot = None
        self.plan_closed = False
        super().__init__(ledger, *args, billing=True)

    @property
    def plan_args(self):
        return self.plan_snapshot.arguments() if self.plan_snapshot else None

    def refresh(self):
        super().refresh()
        self.specs["submit_answer"] = (
            "按问题提交原句和逐字引文。费用只引用已有方案。缺项需指向相应问题。",
            obj({"plan_id": STR, "claims": array(CLAIM), "gaps": array(GAP)}, ["claims", "gaps"]))
        for name, (description, schema) in self.specs.items():
            required = list(schema["required"])
            if name in FINAL or name == "calculate_plan":
                required.append("targets")
            self.specs[name] = description, obj({**schema["properties"], **META}, required)

    def parse(self, fn, *, first=True):
        name = fn["name"]
        if name not in self.specs or len(fn["arguments"]) > 32000:
            raise Invalid("invalid_argument")
        args = decode(fn["arguments"])
        return self._prepare(name, args, first)

    def _prepare(self, name, args, first):
        if name == "calculate_plan" and self.plan_closed:
            raise Invalid("plan_limit")
        validate(args, self.specs[name][1])
        self.task.extract(name, args, first)
        return name, args

    def plan_feedback(self, observation):
        retry = super().plan_feedback(observation)
        if not retry:
            self.plan_closed = True
        return retry

    def direct(self, content):
        self.task.begin()
        if not isinstance(content, str) or len(content) > 32000:
            raise Invalid("invalid_argument")
        data = decode(content)
        # With two slots left the model can still propose the complete inputs.
        # This terminal JSON form cannot choose a tool, ask for a read or loop.
        pure = self.plan is None and isinstance(data, dict) and data.get("output") == "fees_only"
        name, draft = self._prepare("calculate_plan" if pure else "submit_answer", data, True)
        signature = self.preflight(name, draft)
        self.task.accept()
        if pure:
            summary = self.execute(name, draft, signature)
            return {"plan_id": summary["plan_id"], "claims": [], "gaps": []}
        return draft

    def execute(self, name, args, signature=None):
        result = super().execute(name, args, signature)
        if name == "calculate_plan":
            from .plan_repair import PlanSnapshot
            self.scope_refs = [self.ledger.bind(args["refs"][r]) for r in args.get("coverage_refs", ())]
            self.plan_snapshot = PlanSnapshot(self, args)
        return result

    def packet(self):
        return {"questions": [{k: q[k] for k in ("id", "intent", "anchors")} for q in self.task.questions],
                "facts": [{k: f[k] for k in ("id", "subject", "attribute", "role", "value")}
                          for f in self.task.task["facts"]]}
