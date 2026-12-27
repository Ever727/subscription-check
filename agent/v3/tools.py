"""Model tools for an authorized turn. All effects are read-only."""
import json

import web_tools
from agent.budget import WEB_LIMITS
from agent.permissions import Access, Denied
from .arithmetic import MAX_LENGTH
from .calculations import evaluate
from .skills import OPTIONAL


def _unique_pairs(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate_key")
        result[name] = value
    return result


def _reject_constant(_):
    raise ValueError("invalid_constant")


def decode(raw):
    try:
        obj = json.loads(raw, object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
        if not isinstance(obj, dict):
            raise ValueError
        # Reject lone surrogates that cannot be displayed or persisted.
        json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf8")
        return obj
    except (TypeError, ValueError, RecursionError):
        raise ValueError("invalid_json") from None


def _schema(description, required=(), **props):
    return {"description": description, "parameters": {
        "type": "object", "properties": props, "required": list(required),
        "additionalProperties": False}}


def _choices(values):
    return {"type": "string", "enum": list(values)}


def _errors(args, spec):
    invalid = []
    for name, prop in spec["properties"].items():
        if name not in args:
            if name in spec["required"]:
                invalid.append(name)
            continue
        value = args[name]
        if prop["type"] == "array":
            item = prop["items"]
            valid = (isinstance(value, list)
                     and prop.get("minItems", 0) <= len(value) <= prop.get("maxItems", 24)
                     and all(isinstance(v, str) and v.strip() and len(v) <= item.get("maxLength", 128)
                             and ("enum" not in item or v in item["enum"]) for v in value))
        elif prop["type"] == "integer":
            valid = type(value) is int and prop["minimum"] <= value <= 1_000_000
        else:
            valid = (isinstance(value, str) and value.strip() and len(value) <= prop.get("maxLength", 128)
                     and ("enum" not in prop or value in prop["enum"]))
        if not valid:
            invalid.append(name)
    if args.keys() - spec["properties"].keys():
        invalid.append("unknown_field")
    return invalid


class Toolbox:
    def __init__(self, catalog, draft, skills, guard, approve, budget, transport):
        self.catalog, self.skills, self.guard = catalog, skills, guard
        self.memory = draft["memory"]
        self.task = {"request": draft["message"], "scope": draft["scope"], "mode": draft["mode"]}
        self.access = Access(draft["scope"], guard, approve, budget,
                             transport if transport is not None else web_tools)
        self.errors = []
        self.calls = 0
        self.new_images = set()
        self.specs = self._specs()

    def _specs(self):
        ref = {"type": "string", "maxLength": 128}
        specs = {
            "calculate": _schema(
                "仅需先知道运算值以决定下一步时调用。本地计算纯数字四则算式，返回 expression 和 value。"
                "最终答复直接写 {{calc:完整算式}}，不用手抄结果。",
                ["expression"], expression={"type": "string", "maxLength": MAX_LENGTH}),
            "get_task": _schema("读取本轮获准的目标、事实和待核实事项。"),
            "search_memory": _schema(
                "本地搜索获准原件，含中文短词，返回可回读的 source。每次最多12项。", ["query"],
                query=ref, turn={"type": "integer", "minimum": 1}, kind=ref,
                offset={"type": "integer", "minimum": 0}),
            "read_evidence": _schema("回读已获准的原文及相邻段，不再联网。如 E1.3 或网页 W1_1.8。", ["source"], source=ref),
            "consult_skill": _schema("读取任务方法或适用条件示例。", ["name"], name=_choices(OPTIONAL)),
        }
        if any(d["kind"] == "image" for d in self.catalog.docs.values()):
            specs["inspect_image"] = _schema("查看获准的处理后图片，按整页编号引用。", ["source"], source=ref)
        if self.access.enabled and (self.access.planning or self.access.terms):
            find = {"type": "array", "items": {"type": "string", "maxLength": 48},
                    "minItems": 1, "maxItems": 12,
                    "description": "建议给出原文中可能出现的短词，逐词在已下载全文中定位并读上下文。按重要性排序，最多12个，仅本地查找。"}
            specs["read_webpage"] = _schema("按本轮候选或用户提供的 L 编号读取网页正文。", ["link"], link=ref, find=find)
        if self.access.enabled and self.access.planning:
            term = {"type": "string", "maxLength": 48}
            # Place the Skill's query guidance next to the argument being filled.
            # The model selects the source. No query is rewritten here.
            _, _, guidance = self.skills["web_research"].partition("## 搜索词\n")
            keywords = {**term, "description": guidance.split("\n## ", 1)[0].strip()}
            specs["read_webpages"] = _schema(
                "一次读取多个互补来源。将选好的 L 编号一起传入，每页分别返回正文或错误。",
                ["links"], links={"type": "array", "items": ref, "minItems": 2,
                                  "maxItems": WEB_LIMITS["read"]}, find=find)
            specs["propose_search"] = _schema(
                "需查公开信息时提议一次搜索。用户确认后才执行。service 填公开服务名，keywords 填简短公开关键词。"
                "每次提议单独确认。不得包含私人资料、整句提问或链接。",
                ["service", "keywords"], service=term, keywords=keywords)
        elif self.access.enabled and self.access.terms:
            search = dict(fields={"type": "array", "items": _choices(self.access.terms)},
                          language=_choices(("original", "en")))
            specs["search_web"] = _schema("仅选择授权字段名搜索，自动包含服务名。", ["fields"], **search)
            extra = self.access.extra_topics()
            if extra:
                specs["request_search"] = _schema("申请额外的公开搜索主题。", ["fields", "extra_topic"],
                                                  **search, extra_topic=_choices(extra))
        return specs

    def definitions(self):
        return [{"type": "function", "function": {"name": k, **v}} for k, v in self.specs.items()]

    def _invoke(self, name, args):
        if name == "get_task":
            return {**self.task, "memory": self.memory}
        if name == "consult_skill":
            return {"method": self.skills[args["name"]]}
        if name == "search_memory":
            return self.catalog.search(**args)
        if name == "read_evidence":
            return self.catalog.read(args["source"])
        if name == "inspect_image":
            key = args["source"]
            seen = key in self.catalog.seen
            result = self.catalog.read(key, image=True)
            if not seen:
                self.new_images.add(key)
            return result
        if name == "propose_search":
            return self.access.propose_search(**args)
        if name == "read_webpages":
            # Freeze the input set. Do not allow a guessed ID to become valid
            # because it happens to occur on the first page in this batch.
            links = args["links"]
            if len(set(links)) != len(links) or not set(links).issubset(self.access.links.values()):
                raise Denied("请从已有候选中选择不同的 L 编号。", "unknown_link")
            return [{"link": link, **self._run("read_webpage", {"link": link, "find": args.get("find", ())})}
                    for link in links]
        if name == "read_webpage":
            # Never pass local text lookups to the network or permission dialog.
            self.access.preflight(name, {"link": args["link"]})
            page = self.access.read(link=args["link"])
            if self.access.auto and not page.get("text") and page.get("links"):
                return {"links": page["links"], "note": "页面仅提供导航，尚无可引用正文。"}
            return self.catalog.register(page, args.get("find", ()))
        self.access.preflight(name, args)
        return self.access.search(**args)

    def call(self, fn):
        self.guard()
        name = fn["name"]
        self.calls += 1
        if self.calls > 32:
            return self._failure("tool_limit", "本轮工具次数已达上限，请结束调查。")
        if name not in self.specs:
            return self._failure("tool_unavailable", "请只使用当前工具列表，或根据已有材料回答。")
        try:
            args = decode(fn["arguments"])
        except ValueError:
            return self._failure("invalid_json", "请使用工具定义中的 JSON 参数。")
        paths = _errors(args, self.specs[name]["parameters"])
        if paths:
            return self._failure("invalid_fields", "请对照本轮工具定义修正参数。", paths)
        return self._run(name, args)

    def _run(self, name, args):
        try:
            if name == "calculate":
                try:
                    data = evaluate(args["expression"])
                except ValueError as exc:
                    return self._failure("invalid_expression", str(exc), ["expression"])
            else:
                data = self._invoke(name, args)
            self.guard()
            return {"ok": True, "result": data}
        except Denied as error:
            return self._failure(error.code, str(error))
        except web_tools.WebToolError as error:
            hints = {"http_412": "页面拒绝了直接读取。",
                     "http_error": "该页面返回 HTTP 错误。",
                     "connect_failed": "未能连接网页。",
                     "empty_document": "网页没有可用正文。",
                     "search_error": "搜索服务不可用或达到限额。",
                     "copy_unavailable": "未取得与网页匹配的正文。"}
            if error.code in hints:
                return self._failure(error.code, hints[error.code] + "请选用其他来源或说明证据缺口。")
            return self._failure("web_incomplete", "网页请求未完成，请用现有资料。")
        except OSError:
            return self._failure("web_incomplete", "网页请求未完成，请用现有资料。")
        except ValueError as error:
            code = str(error)
            if code not in ("invalid_json", "invalid_fragment", "source_unavailable", "empty_page"):
                code = "invalid_input"
            return self._failure(code, "请使用当前目录编号、允许的参数和已授权的材料。")

    def _failure(self, code, suggestion, paths=()):
        self.errors.append({"code": code, "paths": list(paths)})
        return {"ok": False, "code": code, "paths": list(paths), "next": suggestion}
