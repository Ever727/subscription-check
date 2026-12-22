"""Capabilities exposed to the agent. Tool results are observations, never commands."""
from copy import copy
import json
from pathlib import Path

from .permissions import Access, Denied

SKILLS = ("task_understanding", "subscription_research", "material_analysis", "cost_analysis",
          "subscription_exit", "response_composition", "evidence_review")
LABELS = {
    "request_search": "申请新增公开查询主题",
    "consult_skill": "加载判断规范", "search_web": "查找公开资料", "read_webpage": "核对网页正文",
    "list_evidence": "查看证据目录", "read_evidence": "回看原文", "read_document": "读取文档",
    "inspect_image": "核对图片区域", "calculate": "复算金额", "ask_user": "整理待核实事项",
    "submit_answer": "整理候选结论", "calculate_plan": "核对费用明细和期间",
}


def skill(name):
    if name not in SKILLS:
        raise ValueError("未知技能")
    return (Path(__file__).resolve().parents[1] / "skills" / name / "SKILL.md").read_text("utf-8")


def obj(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False}


def array(item):
    return {"type": "array", "items": item}


def enum(items):
    return {"type": "string", "enum": list(items)}


STR = {"type": "string"}
REF = obj({"id": STR, "quote": STR, "region": STR}, ("id", "quote"))
CLAIM = obj({"text": STR, "refs": array(REF), "calculation": STR}, ("text", "refs"))
INPUT = obj({"value": STR, "unit": enum(["money", "months", "count"]), "currency": STR,
             "id": STR, "quote": STR, "region": STR, "assumption": STR}, ("value", "unit"))
READ = obj({"id": STR, "offset": {"type": "integer"}}, ("id",))
QUESTIONS = {
    "duration": "这次想按几个月计算？", "membership": "您目前属于普通付费会员，还是试用会员？",
    "provider": "这笔订阅是通过哪个渠道付款的？", "scope": "请确认要核对的服务、套餐和地区。",
    "quantity": "请补充本次需要计算的数量。", "date": "请提供页面显示的到期日期或下次扣费时间。",
    "page": "能否补充订阅详情页中与问题相关的文字或已遮盖截图？",
    "correction": "请指出需要更正的是哪一项收费或数量，并提供该项的原值与新值。",
    "agreement_version": "请核对签约时适用的协议版本、生效日期或条款优先顺序。请提供相应原文或已遮盖截图。",
}


SCHEMAS = {
    "consult_skill": ("按需加载专业判断规范，可和读取并列调用。", obj({"name": enum(SKILLS[1:5])}, ["name"])),
    "list_evidence": ("列出编号与位置。", obj({})),
    "read_evidence": ("按 E 编号回读最多 5000 字符，offset 从 0 开始。图片改用 inspect_image。", READ),
    "read_document": ("按 E 编号读取已批准的文本附件，其他文字用 read_evidence，图片用 inspect_image。", READ),
    "inspect_image": ("定位本轮已给图片的核对区域，按图逐字引用。", obj({"id": STR, "region": STR}, ["id", "region"])),
    "read_webpage": ("仅可按搜索或正文返回的 L 编号读取公开原文。", obj({"link": STR}, ["link"])),
    "calculate": ("用具名输入复算费用。1至16项十进制字符串，逐项附id与quote并核对币种、单位。"
                  "同一原件复用同一E编号，靠不同引文定位。仅非金额可用assumption替代引文，不得同时填写。"
                  "currency 为三位币种代码，表达式仅用变量、0、1、四则运算和 min/max/ceil。",
                  obj({"expression": STR, "currency": STR,
                       "inputs": {"type": "object", "additionalProperties": INPUT}},
                      ["expression", "currency", "inputs"])),
    "submit_answer": ("提交待审答句。每句不超过650字，refs含1至10条E编号和600字内逐字原文，图片附100字内region。"
                      "计算句如“首月合计{amount}。”，calculation填本轮对应K编号。禁止“合计{amount}元”或合并多笔金额。"
                      "每句比较两份规则时都须引用两个不同文档的相关原文，用户自述不计文档。"
                      "规则冲突时说明分歧，gaps用agreement_version，禁止替用户选定一方。"
                      "gaps仅填写缺项编号，禁止自由文本。单独调用。", obj({"claims": array(CLAIM), "gaps": array(STR)}, ["claims", "gaps"])),
    "ask_user": ("只需澄清一项时使用。更正对象不明选 correction；已能部分回答时用 submit_answer。",
                 obj({"field": enum(QUESTIONS)}, ["field"])),
}


GAP_FIELDS = tuple(QUESTIONS) + ("region", "channel", "terms", "price")
BILLING_GAPS = GAP_FIELDS + ("activation",)
PLAN_REF = obj({**REF["properties"], "value": STR, "currency": STR,
                "unit": enum(["money", "months", "count", "periods", "years"])}, ["id", "quote"])
STAGE = obj({"price": {**STR, "description": "本段单价的引用名。"},
             "duration_ref": {**STR, "description": "仅限条款明确规定的本段固定期限。持续费率省略此字段。"},
             "condition_refs": array(STR)}, ["price"])
CHARGE = obj({"kind": enum(["recurring", "once"]), "basis": enum(["month", "year"]),
              "stages": array(STAGE), "price": STR, "event": STR, "quantity": STR,
              "condition_refs": array(STR), "label": STR}, ["kind"])
PLAN_TOOL = (
    "单独调用。即使后段缺价，也要先核算已知部分。纯费用任务用 output=fees_only 直接送审。"
    "refs 为具名逐字引文，每项含 id、quote。数值与单位唯一时可省 value、unit。"
    "horizon 引用户选的整个期间。recurring 用 basis 和 stages，单一持续价可简写为 price。"
    '分段示例 [{"price":"offer","duration_ref":"term"},{"price":"base"}]。'
    "duration_ref 只指向条款期限。缺后段价时保留有期限的已知段，gaps 填 price。"
    "once 用 price 和 event，本次开通须另引用户或账户依据。是否新开通未知用 activation。"
    "coverage_refs 仅引无其他费用等完整范围声明，单项免收用 condition_refs。所有引用名须定义，禁止传公式、次数或合计。",
    obj({"goal": enum(["first_period", "period_cost", "remaining_due", "scenario"]),
         "currency": STR, "horizon": STR, "refs": {"type": "object", "additionalProperties": PLAN_REF},
         "charges": array(CHARGE), "coverage_refs": array(STR), "condition_refs": array(STR),
         "output": {**enum(["fees_only", "draft"]), "description": "只核算费用选 fees_only。另有目标选 draft 后再提交。"},
         "gaps": array(enum(BILLING_GAPS))}, ["goal", "currency", "horizon", "refs", "charges"]))
PLAN_SUBMIT = (
    '仅问计费时只提交 {"plan_id":"工具返回的编号"}，明细、依据、更正由系统填写。'
    "另有非费用目标才填 claims。gaps 只填缺项编号。未调用计费工具时须提供 claims 和 gaps。"
    "核对两份规则须分别引用双方原文，冲突用 agreement_version 追问。",
    obj({"plan_id": STR, "claims": array(obj({"text": STR, "refs": array(REF)}, ["text", "refs"])),
         "gaps": array(enum(BILLING_GAPS))}))
LEGACY_QUESTIONS = {question: name for name, question in QUESTIONS.items()}
LEGACY_QUESTIONS["请确认购买渠道。"] = "provider"
FINAL = {"ask_user", "submit_answer"}
WEB = {"search_web", "request_search", "read_webpage"}


def normalize_draft(draft):
    """A nonempty candidate list with no gap field still requires independent review."""
    if isinstance(draft, dict) and "plan_id" in draft:
        draft = {"claims": [], "gaps": [], **draft}
    if (isinstance(draft, dict) and set(draft) == {"claims"}
            and isinstance(draft["claims"], list) and draft["claims"]):
        return {**draft, "gaps": []}
    if isinstance(draft, dict) and isinstance(draft.get("gaps"), list):
        return {**draft, "gaps": [LEGACY_QUESTIONS.get(v, v) if isinstance(v, str) else v
                                  for v in draft["gaps"]]}
    return draft


class Invalid(Denied):
    """A path from the schema, never an attacker-supplied key or value."""
    def __init__(self, code, path="", allowed=(), message="请按当前工具定义修改参数。"):
        super().__init__(message, code)
        self.path = path
        self.allowed = list(allowed)


def _upgrade_stages(args):
    """Translate unambiguous v2.2 tool calls before strict validation of the new schema."""
    if not isinstance(args, dict) or not isinstance(args.get("charges"), list):
        return
    for i, charge in enumerate(args["charges"]):
        if not isinstance(charge, dict) or not isinstance(charge.get("stages"), list):
            continue
        for j, stage in enumerate(charge["stages"]):
            if not isinstance(stage, dict) or "length" not in stage:
                continue
            length = stage.pop("length")
            refs = args.get("refs")
            if "duration_ref" in stage or (length == "remaining" and isinstance(refs, dict) and length in refs):
                raise Invalid("invalid_stage", f"charges[{i}].stages[{j}]",
                              message='移除旧字段 length。固定期限用 duration_ref 引条款，持续段只写 {"price":"单价引用名"}。')
            if length != "remaining":
                stage["duration_ref"] = length


def validate(value, schema, path=""):
    kind = schema["type"]
    expected = {"object": dict, "array": list, "string": str, "integer": int}
    if type(value) is not expected[kind]:
        raise Invalid("wrong_type", path)
    if kind == "object":
        props = schema.get("properties", {})
        for required in schema.get("required", []):
            if required not in value:
                raise Invalid("missing_field", (path + "." + required).lstrip("."))
        for key, data in value.items():
            field = props.get(key, schema["additionalProperties"])
            if not field or not isinstance(key, str) or not key:
                raise Invalid("field_not_allowed", path, props)
            validate(data, field, (path + "." + (key if key in props else "*")).lstrip("."))
    elif kind == "array":
        if len(value) > 24:
            raise Invalid("too_long", path)
        for i, item in enumerate(value):
            validate(item, schema["items"], f"{path}[{i}]")
    elif kind == "string":
        if not value.strip() or len(value) > 1500:
            raise Invalid("invalid_length", path)
        if "enum" in schema and value not in schema["enum"]:
            raise Invalid("field_not_allowed", path, schema["enum"], "请使用本轮列出的选项或字段编号。")


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Invalid("duplicate_field")
    return result


def decode(text):
    try:
        return json.loads(text, object_pairs_hook=unique_object, parse_constant=lambda _: None)
    except (json.JSONDecodeError, RecursionError):
        raise Invalid("invalid_json") from None


class Tools:
    task = None

    def __init__(self, ledger, scope, guard, approve, budget, transport, progress, *, billing=False):
        self.ledger, self.progress, self.budget = ledger, progress, budget
        self.access = Access(scope, guard, approve, budget, transport)
        self.actions, self.seen, self.stale = [], set(), 0
        self.cache = {}
        self.billing = billing
        self.plan = None
        self.rejected_plan_id = None
        self.plan_attempts = 0
        self.plan_retries = set()
        self.refresh()

    def refresh(self):
        self.specs = dict(SCHEMAS)
        desc, spec = self.specs["submit_answer"]
        self.specs["submit_answer"] = (desc, obj({"claims": spec["properties"]["claims"],
                                                "gaps": array(enum(GAP_FIELDS))}, ["claims", "gaps"]))
        if self.billing:
            del self.specs["calculate"]
            self.specs["calculate_plan"] = PLAN_TOOL
            self.specs["submit_answer"] = PLAN_SUBMIT
        if self.access.enabled and self.access.terms:
            search = {"fields": array(enum(self.access.terms)), "language": enum(["en", "original"])}
            fields = [key for key in ("region", "topic1") if key in self.access.terms]
            if not fields:
                fields = [next(iter(self.access.terms))]
            sample = json.dumps(fields, separators=(",", ":"))
            self.specs["search_web"] = ("仅用 public_fields 的字段编号，自动带上已批准服务名。"
                f"例如 fields={sample}。不接受扩权参数。再用 read_webpage 读取 L 编号对应的正文。",
                obj(search, ["fields"]))
            extra = self.access.extra_topics()
            if extra:
                self.specs["request_search"] = ("现有主题不足时申请新增一项公开主题，只在获批后执行这条查询。",
                    obj({**search, "extra_topic": enum(extra)}, ["fields", "extra_topic"]))
        else:
            del self.specs["read_webpage"]
        if not any(r["kind"] == "image" for r in self.ledger.records.values()):
            del self.specs["inspect_image"]

    def definitions(self):
        self.refresh()
        return [{"type": "function", "function": {"name": n, "description": d, "parameters": s}}
                for n, (d, s) in self.specs.items()]

    def parse(self, fn, *, first=True):
        name = fn["name"]
        if name not in self.specs:
            if name == "request_search" and "search_web" in self.specs:
                raise Invalid("approval_unavailable", message="本轮无法申请新主题，请使用已有公开范围。")
            raise Invalid("unknown_tool", allowed=self.specs, message="请选择本轮可用工具。")
        if len(fn["arguments"]) > 32000:
            raise Invalid("too_long", message="请缩短工具参数。")
        args = decode(fn["arguments"])
        if name == "calculate_plan":
            _upgrade_stages(args)
        if name == "submit_answer":
            args = normalize_draft(args)
            if self.billing and isinstance(args, dict) and "plan_id" not in args:
                # The short form only applies to a referenced plan.
                for field in ("claims", "gaps"):
                    if field not in args:
                        raise Invalid("missing_field", field, message="未引用方案时请提交 claims 和 gaps 数组。")
        validate(args, self.specs[name][1])
        return name, args

    def preflight(self, name, args):
        """Validate without prompting, charging, mutating the ledger or making requests."""
        if name not in self.specs:
            raise Invalid("unknown_tool", allowed=self.specs)
        if name == "calculate_plan":
            # The compiler reads this turn's ledger. Nothing becomes publishable in preflight.
            self._build_plan(args)
        if name == "submit_answer" and self.billing:
            self.submitted_plan(args)
        if name in WEB:
            return ("web", self.access.preflight(name, args))
        if name in ("read_evidence", "read_document", "inspect_image"):
            row = self.ledger.records.get(args["id"])
            if not row:
                raise Invalid("stale_reference", "id", message="请先查看本轮证据目录。")
            if name == "inspect_image":
                if row["kind"] != "image" or len(args["region"]) > 100:
                    raise Invalid("wrong_material", message="请选择图片编号并指定100字内的区域。")
            else:
                if row["kind"] == "image":
                    raise Invalid("wrong_material", "id", message="图片请使用 inspect_image 核对区域。")
                if name == "read_document" and row["kind"] != "text":
                    raise Invalid("wrong_material", "id", message="请改用 read_evidence 回读非附件文字。")
                if not 0 <= args.get("offset", 0) <= len(row["content"]):
                    raise Invalid("invalid_offset", "offset")
                return ("text", args["id"], args.get("offset", 0))
        if name == "calculate":
            # A bad calculation in a mixed batch must not allow an earlier search to escape.
            shadow = copy(self.ledger)
            shadow.calculations = dict(self.ledger.calculations)
            shadow.compute(**args)
        if name == "list_evidence":
            return (name, self.ledger.version)
        return (name, json.dumps(args, sort_keys=True))

    def _build_plan(self, args):
        from .billing import build_plan
        from .plan_inputs import normalize_plan
        validate(args, PLAN_TOOL[1])
        if self.plan_attempts >= 2:
            raise Invalid("plan_limit", message="费用方案已修订过，请保留有依据的结论并收尾。")
        normalized, changes = normalize_plan(self.ledger, args)
        plan = build_plan(self.ledger, normalized, "P2" if self.plan else "P1")
        changes.extend("event" for item in plan["items"] if item["calculation"]["billing"].get("event_inferred"))
        if changes:
            plan["summary"]["normalized"] = changes
        if args.get("output") == "fees_only":
            plan["summary"]["next"] = "费用表与待核实事项将直接送审。"
        return plan

    def plan_feedback(self, observation):
        """A bad envelope never writes a plan or consumes a business revision."""
        if observation["next"] != "revise_args":
            return False
        kind = "invocation" if observation["code"] in {
            "mixed_plan", "invalid_json", "duplicate_field", "field_not_allowed",
            "wrong_type", "missing_field", "invalid_length", "too_long"
        } else "argument"
        observation["retry_kind"] = kind
        if kind in self.plan_retries or self.plan_attempts >= 2:
            observation.update(next="use_evidence", note="此类错误已修正过。请用仍然有效的依据收尾，不得口算。")
            return False
        self.plan_retries.add(kind)
        return True

    def submitted_plan(self, draft):
        """Check the reference on function calls and on direct JSON drafts alike."""
        key = draft.get("plan_id")
        if key is None and self.plan is None:
            return None
        if self.plan and not key:
            raise Invalid("missing_plan", "plan_id", message="请用 plan_id 提交已生成的费用表。")
        if (not self.plan or self.rejected_plan_id == key
                or self.plan["id"] != key or self.plan["version"] != self.ledger.version
                or self.plan["turn"] != self.ledger.turn):
            raise Invalid("stale_reference", "plan_id", message="请核对此轮最新方案和证据版本。")
        return self.plan

    def execute(self, name, args, signature=None):
        if name not in self.specs:
            raise Invalid("unknown_tool", allowed=self.specs)
        if signature is None:
            signature = self.preflight(name, args)
        if signature in self.seen:
            if name == "list_evidence":
                return self.cache[signature]
            raise Denied("已有相同动作，请看已有结果。", "repeated_action")
        self.seen.add(signature)
        self.progress("tool", LABELS[name])
        self.actions.append(name)
        if name == "consult_skill":
            return {"skill": skill(args["name"])}
        if name in ("search_web", "request_search"):
            return self.access.search(**args)
        if name == "read_webpage":
            page = self.access.read(**args)
            key = self.ledger.web(page)
            return {"document": self.ledger.excerpt(key, length=5000) if key else None,
                    "links": page["links"][:25]}
        if name == "calculate":
            return self.ledger.compute(**args)
        if name == "calculate_plan":
            self.plan = self._build_plan(args)
            self.plan_attempts += 1
            return self.plan["summary"]
        if name == "list_evidence":
            rows = [self.ledger.excerpt(k, length=100) for k in self.ledger.records]
            self.cache[signature] = rows
            return rows
        if name in ("read_evidence", "read_document"):
            return self.ledger.excerpt(args["id"], args.get("offset", 0), 5000)
        if name == "inspect_image":
            row = self.ledger.records[args["id"]]
            return {"id": args["id"], "page": row.get("page"), "region": args["region"],
                    "note": "仅定位，请对照已提供的同编号图片，不清晰处请求用户核对。"}
        raise Denied("工具参数不匹配")
