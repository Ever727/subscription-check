"""The r2 wire contract. Translate explicit choices into the existing local ledger."""
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from .actions_v25 import FACT, LOCATOR, STR, TaskActions, _user_anchors
from .evidence import EvidenceError
from .state import R2
from .task_evidence import location
from .tools import (BILLING_GAPS, QUESTIONS, SKILLS, Invalid, Tools,
                    array, decode, enum, obj, validate)

# A single, shallow schema works with the provider's tool interface. Check the
# conditional fields after decoding, before allocating any durable identifiers.
REF = obj(LOCATOR["properties"], ["id"])
QUESTION = obj({"id": STR, "intent": STR, "anchors": array(LOCATOR)})
CLAIM = obj({"text": STR, "refs": array(REF), "uses": array(STR)}, ["text"])
GAP = obj({"field": enum(BILLING_GAPS), "text": STR}, ["field", "text"])
ANSWER = obj({"question": QUESTION, "claims": array(CLAIM), "gaps": array(GAP),
              "plan_id": STR}, ["question"])
SCOPE = {"scope_refs": array(REF), "condition_refs": array(REF)}
PERIOD_FIELDS = ("期间", "使用期限")
STAGE = obj({"price": REF, "duration_ref": REF, **SCOPE}, ["price"])
CHARGE = obj({"kind": enum(["recurring", "once"]), "basis": enum(["month", "year"]),
              "quantity": REF, "event": REF, "price": REF, "label": STR,
              "stages": array(STAGE), **SCOPE}, ["kind"])
CHANGE = obj({**FACT["properties"], "question": QUESTION}, FACT["required"])
CHANGES = {"fact_changes": array(CHANGE)}
PLAN = obj({"question": QUESTION, "goal": enum(["period_cost", "remaining_due", "scenario", "first_period"]),
            "horizon": REF, "currency": STR, "charges": array(CHARGE),
            "explanation": enum(["requested", "optional"]),
            "gaps": array(enum(BILLING_GAPS)), "condition_refs": array(REF), **CHANGES},
           ["question", "goal", "currency", "charges"])
SUBMIT = obj({"answers": array(ANSWER), **CHANGES,
              "withdraw_questions": array(obj({"target": STR, "anchors": array(LOCATOR)}, ["target", "anchors"]))},
             ["answers"])
ASK = obj({"question": QUESTION, "field": enum(QUESTIONS), **CHANGES}, ["question", "field"])


def skill_r2(name):
    if name not in SKILLS:
        raise Invalid("unknown_skill")
    text = (Path(__file__).resolve().parents[1] / "skills" / R2 / name / "SKILL.md").read_text("utf-8")
    if not text.startswith("# " + R2 + " / " + name + "\n"):
        raise Invalid("skill_version")
    return text


def locator(cite):
    return {k: cite[k] for k in ("id", "quote", "offset", "region") if k in cite}


class Actions(TaskActions):
    def begin(self):
        super().begin()
        self.pending_horizons = set()
        self.pending_prereq = None
        self.pending_explanation = False

    def accept(self):
        super().accept()
        if self.pending_plan is not None:
            self.plan_prereq = self.pending_prereq
            self.explanation_required = self.pending_explanation
            self.ledger.r2_horizons = self.pending_horizons

    def question(self, item):
        if set(item) == {"id"}:
            if not any(q["id"] == item["id"] for q in self.questions):
                raise Invalid("invalid_target", "question.id", [q["id"] for q in self.questions],
                              '选择已列出的 Q，或用 {"intent":"待答事项","anchors":[{"id":"E编号","quote":"用户原话"}]} 登记。')
            return item["id"]
        if set(item) != {"intent", "anchors"}:
            raise Invalid("missing_anchor", "question", message="新问题需给 intent 和用户原话 anchors，已有问题只填 id。")
        anchors = _user_anchors(self.ledger, item["anchors"])
        for q in self.proposed:
            if q["anchors"] == anchors and q["intent"] == item["intent"]:
                return q["id"]
        qid = f"Q{len(self.proposed)+1}"
        self.proposed.append({"id": qid, "question_id": uuid4().hex,
                              "intent": item["intent"], "anchors": anchors})
        return qid

    def stable(self, qid):
        return next(q["question_id"] for q in self.proposed if q["id"] == qid)

    def changes_for(self, args, qids, name):
        for item in args.pop("fact_changes", []):
            if name == "ask_user" and item["op"] != "suspend":
                raise Invalid("review_required")
            qid = self.question(item["question"]) if "question" in item else (
                qids[0] if len(qids) == 1 else None)
            if qid not in qids:
                raise Invalid("invalid_target", "fact_changes.question")
            change = self._fact(item)
            prior = next((f for f in self.task["facts"] if f["fact_id"] == change.get("fact")), None)
            if prior and prior.get("question_id") not in (None, self.stable(qid)):
                raise Invalid("wrong_applicability")
            if item["op"] == "suspend":
                _user_anchors(self.ledger, item["refs"], current=True)
            if "new" in change:
                new = change["new"]
                new["question_id"] = self.stable(qid)
                if new["role"] in ("choice", "assumption") and new["attribute"] in PERIOD_FIELDS:
                    facts = [*self.task["facts"], *(op["new"] for op in self.changes + self.pending_changes
                                                    if "new" in op)]
                    if any(f.get("question_id") == new["question_id"] and f["role"] == new["role"]
                           and f["attribute"] in PERIOD_FIELDS and f["fact_id"] != change.get("fact")
                           for f in facts):
                        raise Invalid("explicit_replace_required", "fact_changes",
                                      message="同一问题已有期间。明确变更请用 replace 并选择原事实。")
            self.pending_changes.append(change)


class R2Tools(Tools):
    skill_loader = staticmethod(skill_r2)

    def __init__(self, ledger, task, scope, guard, approve, budget, transport, progress):
        if scope.get("web"):
            raise Invalid("permission_denied")
        self.task = Actions(ledger, task)
        self.task.plan_prereq = None
        self.last_args = None
        self.ledger = ledger
        ledger.r2_horizons = set()
        super().__init__(ledger, scope, guard, approve, budget, None, progress, billing=True)

    def refresh(self):
        super().refresh()
        self.specs.update({
            "calculate_plan": ("按一个问题核算。horizon 指用户期间，duration_ref 指阶段长度，每阶段单独给 scope_refs。"
                               "已知部分也可算。不得自填总额。", PLAN),
            "submit_answer": ("按问题分组提交待审原句和追问。金额解释用 uses 选择最新计算行。", SUBMIT),
            "ask_user": ("只有一个问题且尚无可答内容才直接澄清。犹豫时同时挂起旧选择。", ASK),
        })

    def packet(self):
        facts = []
        for f in self.task.task["facts"]:
            qid = next((q["id"] for q in self.task.questions if q["question_id"] == f.get("question_id")), None)
            if f.get("question_id") and not qid:
                continue
            facts.append({**{k: f[k] for k in ("id", "role", "subject", "attribute", "value")},
                          "question": qid, "validity": f["validity"],
                          "refs": [locator(self.ledger.resolve(a)) for a in f["refs"]]})
        return {"questions": [{k: q[k] for k in ("id", "intent", "anchors")} for q in self.task.questions],
                "facts": facts, "fragments": {k: locator(v) for k, v in self.ledger.refs.items()}}

    def cite(self, ref, path, target=None):
        key = ref["id"]
        if key.startswith("F"):
            f = next((f for f in self.task.task["facts"] if f["id"] == key), None)
            if (set(ref) != {"id"} or not f or not target or len(f["refs"]) != 1
                    or f["validity"] != "active" or f.get("question_id") != self.task.stable(target)
                    or any(op.get("fact") == f["fact_id"] for op in self.task.pending_changes + self.task.changes)):
                raise Invalid("stale_reference", path)
            if path == "horizon" and f["role"] not in ("choice", "assumption"):
                raise Invalid("wrong_duration_source", path)
            return self.ledger.resolve(f["refs"][0])
        if key.startswith("R") and set(ref) != {"id"}:
            raise Invalid("invalid_argument", path)
        try:
            cite = self.ledger.citation(key if key.startswith("R") else ref)
        except EvidenceError as exc:
            if exc.code == "ambiguous_reference":
                # Avoid exposing context from a not-yet-read section.
                exc.errors = [{"offset": c["offset"]} for c in exc.errors[:3]]
            raise
        if cite["kind"] != "image":
            a, z = cite["offset"], cite["offset"] + len(cite["quote"])
            if not any(x <= a and z <= y for x, y in self.ledger.records[cite["id"]]["read_ranges"]):
                raise Invalid("unread_source", path, message="请先回读包含引文的原件区间。")
        return cite

    def _horizon(self, args, qid):
        ref = args.get("horizon")
        facts = [f for f in self.task.task["facts"] if f.get("attribute") in PERIOD_FIELDS
                 and f.get("question_id") == self.task.stable(qid)
                 and f["role"] in ("choice", "assumption")]
        def wrong(code):
            error = Invalid(code, "horizon", [f["id"] for f in facts],
                            "请明确选用同问题的用户期间。优惠期只用于 duration_ref。")
            error.candidates = [{"id": f["id"], "role": f["role"], "quote": f["refs"][0]["quote"]}
                                for f in facts[:3]]
            raise error
        if not ref:
            wrong("missing_binding")
        cite = self.cite(ref, "horizon", qid)
        if args["goal"] == "remaining_due":
            return cite
        if cite["kind"] != "user":
            wrong("wrong_duration_source")
        role = "assumption" if args["goal"] == "scenario" else "choice"
        if cite["historical"]:
            matched = [f for f in facts if f["role"] == role and any(
                location(cite) == r for r in f["refs"])]
            if len(matched) != 1 or any(op.get("fact") == matched[0]["fact_id"]
                                       for op in self.task.changes + self.task.pending_changes):
                wrong("wrong_duration_source")
            self.task.pending_horizons.add((cite["id"], cite["offset"], cite["quote"]))
        else:
            # Only a model-selected user quote can create a duration. Replacing
            # a choice needs an explicit replace operation, never a best guess.
            ops = self.task.changes + self.task.pending_changes
            same = [i for i, op in enumerate(ops, 1) if "new" in op and
                    op["new"].get("question_id") == self.task.stable(qid) and
                    op["new"]["attribute"] in PERIOD_FIELDS and op["new"]["role"] == role]
            if same:
                if len(same) != 1 or location(cite) not in ops[same[0]-1]["refs"]:
                    wrong("wrong_duration_source")
                self.task.pending_prereq = same[0]
            else:
                if any(f["role"] == role for f in facts):
                    wrong("explicit_replace_required")
                self.task.changes_for({"fact_changes": [{"op": "add", "subject": "用户", "role": role,
                    "attribute": "期间", "value": cite["quote"], "refs": [locator(cite)]}]}, [qid], "calculate_plan")
                self.task.pending_prereq = len(self.task.changes) + len(self.task.pending_changes)
        return cite

    def _plan(self, args, terminal):
        qid = self.task.question(args.pop("question"))
        self.task.pending_plan = [qid]
        self.task.pending_explanation = args.pop("explanation", "optional") == "requested"
        self.task.changes_for(args, [qid], "calculate_plan")
        if terminal and len(self.task.proposed) != 1:
            raise Invalid("mixed_plan")
        refs = {}

        def bind(cite):
            value = locator(cite)
            key = next((k for k, row in refs.items() if row == value), f"r{len(refs)+1}")
            refs[key] = value
            return key

        args["horizon"] = bind(self._horizon(args, qid))

        def convert(row, prefix):
            for key in ("price", "quantity", "event", "duration_ref"):
                if key in row:
                    row[key] = bind(self.cite(row[key], prefix + key, qid))
            for key in SCOPE:
                if key in row:
                    row[key] = [bind(self.cite(r, prefix + key, qid)) for r in row[key]]

        convert(args, "")
        for i, charge in enumerate(args["charges"]):
            prefix = f"charges[{i}]."
            convert(charge, prefix)
            for j, stage in enumerate(charge.get("stages", [])):
                convert(stage, prefix + f"stages[{j}].")
        return {**args, "output": "fees_only" if terminal else "draft", "refs": refs}

    def _answer(self, args):
        result = {"claims": [], "gaps": []}
        targets = []
        for group in args.pop("answers"):
            qid = self.task.question(group["question"])
            if qid in targets:
                raise Invalid("duplicate_question")
            targets.append(qid)
            if "plan_id" in group:
                if [qid] != self.task.plan_targets or "plan_id" in result:
                    raise Invalid("wrong_applicability", "answers.plan_id")
                result["plan_id"] = group["plan_id"]
            for c in group.get("claims", []):
                # The frozen candidate builder checks each claim's evidence and
                # calculation dependencies without discarding valid siblings.
                result["claims"].append({**c, "targets": [qid]})
            for gap in group.get("gaps", []):
                result["gaps"].append({**gap, "targets": [qid]})
        for row in args.get("withdraw_questions", []):
            qid = self.task.question({"id": row["target"]})
            if qid in targets or any(w["target"] == qid for w in self.task.pending_withdrawals):
                raise Invalid("invalid_target")
            self.task.pending_withdrawals.append({"target": qid,
                "anchors": _user_anchors(self.ledger, row["anchors"], current=True)})
        if not any(result.values()) and not self.task.pending_withdrawals:
            raise Invalid("empty_draft")
        self.task.changes_for(args, targets, "submit_answer")
        if self.plan and self.task.pending_changes:
            raise Invalid("stale_reference", "fact_changes", message="已核算后不能修改条件，请先重新计算。")
        return result

    def prepare(self, name, args, *, terminal=False):
        if name not in self.specs:
            raise Invalid("unknown_tool", allowed=self.specs)
        validate(args, self.specs[name][1])
        if name == "calculate_plan":
            args = self._plan(args, terminal)
        elif name == "submit_answer":
            args = self._answer(args)
        elif name == "ask_user":
            qid = self.task.question(args.pop("question"))
            if self.plan or len(self.task.proposed) != 1:
                raise Invalid("review_required")
            self.task.changes_for(args, [qid], name)
            if args["field"] == "duration" and any(
                    f.get("attribute") in PERIOD_FIELDS and f["role"] == "choice"
                    and f.get("question_id") == self.task.stable(qid)
                    and not any(op.get("fact") == f["fact_id"] for op in self.task.pending_changes)
                    for f in self.task.task["facts"]):
                raise Invalid("missing_binding", "fact_changes",
                              message="已有明确选择。请选用该事实，或在用户犹豫时用本轮原话 suspend。")
        return name, args

    def parse(self, fn, *, first=True):
        if not isinstance(fn["arguments"], str) or len(fn["arguments"]) > 32000:
            raise Invalid("too_long")
        return self.prepare(fn["name"], decode(fn["arguments"]))

    def direct(self, content, *, closing=False):
        self.task.begin()
        if not isinstance(content, str) or len(content) > 32000:
            raise Invalid("invalid_argument")
        data = decode(content)
        terminal = isinstance(data, dict) and data.get("output") == "fees_only"
        if terminal:
            if not closing or self.plan:
                raise Invalid("review_required", "output", message="请先调用 calculate_plan 读取计算结果。")
            data.pop("output")
        name, args = self.prepare("calculate_plan" if terminal else "submit_answer", data, terminal=terminal)
        signature = self.preflight(name, args)
        self.task.accept()
        if terminal:
            summary = self.execute(name, args, signature)
            return {"plan_id": summary["plan_id"], "claims": [], "gaps": []}
        return args

    def _build_plan(self, args):
        from .billing_r2 import build_r2
        if self.plan_attempts >= 2:
            raise Invalid("plan_limit")
        ledger = deepcopy(self.ledger)
        ledger.r2_horizons = self.task.pending_horizons
        return build_r2(ledger, deepcopy(args), "P2" if self.plan else "P1")

    def execute(self, name, args, signature=None):
        if name == "consult_skill":
            validate(args, self.specs[name][1])
            self.seen.add(signature)
            self.actions.append(name)
            return {"skill": self.skill_loader(args["name"])}
        result = super().execute(name, args, signature)
        if name == "calculate_plan":
            self.last_args = deepcopy(args)
            # Always expose the actual row identifiers to the explainer.
            result = {**result, "question": self.task.plan_targets[0], "plan_id": self.plan["id"],
                      "next": "submit_answer"}
            result.pop("check_coverage", None)
        return result

    def plan_feedback(self, observation):
        key = (observation["code"], observation.get("path"))
        retry = key not in self.plan_retries and self.plan_attempts < 2
        self.plan_retries.add(key)
        if not retry:
            observation["next"] = "use_evidence"
        return retry
