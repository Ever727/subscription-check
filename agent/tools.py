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
    "submit_answer": "整理候选结论",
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
LEGACY_QUESTIONS = {question: name for name, question in QUESTIONS.items()}
LEGACY_QUESTIONS["请确认购买渠道。"] = "provider"
FINAL = {"ask_user", "submit_answer"}
WEB = {"search_web", "request_search", "read_webpage"}


def normalize_draft(draft):
    """A nonempty candidate list with no gap field still requires independent review."""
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
    def __init__(self, ledger, scope, guard, approve, budget, transport, progress):
        self.ledger, self.progress, self.budget = ledger, progress, budget
        self.access = Access(scope, guard, approve, budget, transport)
        self.actions, self.seen, self.stale = [], set(), 0
        self.cache = {}
        self.refresh()

    def refresh(self):
        self.specs = dict(SCHEMAS)
        desc, spec = self.specs["submit_answer"]
        self.specs["submit_answer"] = (desc, obj({"claims": spec["properties"]["claims"],
                                                "gaps": array(enum(GAP_FIELDS))}, ["claims", "gaps"]))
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

    def parse(self, fn):
        name = fn["name"]
        if name not in self.specs:
            if name == "request_search" and "search_web" in self.specs:
                raise Invalid("approval_unavailable", message="本轮无法申请新主题，请使用已有公开范围。")
            raise Invalid("unknown_tool", allowed=self.specs, message="请选择本轮可用工具。")
        if len(fn["arguments"]) > 32000:
            raise Invalid("too_long", message="请缩短工具参数。")
        args = decode(fn["arguments"])
        if name == "submit_answer":
            args = normalize_draft(args)
        validate(args, self.specs[name][1])
        return name, args

    def preflight(self, name, args):
        """Validate without prompting, charging, mutating the ledger or making requests."""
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

    def execute(self, name, args, signature=None):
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
