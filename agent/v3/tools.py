"""Model tools for an authorized turn. All effects are read-only."""
import json
import re
from urllib.parse import urlsplit

import web_tools
from agent.permissions import Access, Denied
from .arithmetic import MAX_LENGTH
from .calculations import evaluate
from .language import reply_language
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
            valid = (isinstance(value, list) and len(value) <= 24
                     and all(v in prop["items"]["enum"] for v in value))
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


def _reading_priority(entry):
    """Prefer help articles and agreements, without assuming they are official."""
    parsed = urlsplit(entry["url"])
    path = parsed.path.lower()
    if re.search(r"/(?:activity[-/]|promo(?:tion)?/|blog/|opus/|forums?/|community/)", path):
        return 3
    if re.search(r"\b(?:help|support|legal|docs)\.", parsed.hostname or "") or re.search(
            r"/(?:help|support|articles|legal|polic(?:y|ies))/|(?:protocol|agreement|terms)(?:\W|$)", path):
        return 0
    return 1 if web_tools.TERMS_LINK.search(path) else 2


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
            "read_evidence": _schema("读取本轮目录里的原文。长文第3段用 E1.3。", ["source"], source=ref),
            "consult_skill": _schema("读取任务方法或适用条件示例。", ["name"], name=_choices(OPTIONAL)),
        }
        if any(d["kind"] == "image" for d in self.catalog.docs.values()):
            specs["inspect_image"] = _schema("查看获准的处理后图片，按整页编号引用。", ["source"], source=ref)
        if self.access.enabled and self.access.terms:
            search = dict(fields={"type": "array", "items": _choices(self.access.terms)},
                          language=_choices(("original", "en")))
            specs["search_web"] = _schema("仅选择授权字段名搜索，自动包含服务名。", ["fields"], **search)
            specs["read_webpage"] = _schema("用搜索返回的 L 编号读取网页正文。", ["link"], link=ref)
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
        self.access.preflight(name, args)
        if name == "read_webpage":
            page = self.access.read(**args)
            if self.access.auto and not page.get("text") and page.get("links"):
                return {"links": page["links"], "note": "页面仅提供导航，尚无可引用正文。"}
            return self.catalog.register(page)
        return self.access.search(**args)

    def initial_web(self, progress):
        """Use the same call counters, permissions, cancellation and evidence store as model tools."""
        if not (self.access.auto or self.access.seeds) or "search_web" not in self.specs:
            return {}
        log = {"read": [], "candidates": []}
        # Bodies are in the evidence catalog. Keep only navigation hints and
        # diagnostic codes here, never search snippets or duplicate documents.
        def hints(rows):
            return [{**r, "url": r["url"][:240]} for r in rows[:12]]

        def read(entry):
            progress("reading", "正在读取公开网页")
            response = self.call({"name": "read_webpage", "arguments": json.dumps({"link": entry["link"]})})
            result = response.get("result", {})
            item = {"link": entry["link"], "links": hints(result.get("links", []))}
            if result.get("id"):
                item["source"] = result["id"]
            else:
                item["error"] = response.get("code", "empty_page")
            log["read"].append(item)
            return "source" in item

        for entry in self.access.seeds:
            if entry["url"] not in self.access.seen:
                read(entry)
        if self.access.auto and not self.catalog.web:
            progress("searching", "正在用已确认的公开字段搜索")
            fields = list(self.access.terms)
            log["searched_fields"] = fields
            language = "en" if reply_language(self.task["request"]) == "en" else "original"
            response = self.call({"name": "search_web", "arguments": json.dumps(
                {"fields": fields, "language": language})})
            candidates = response.get("result", {}).get("candidates", [])
            log["candidates"] = hints(candidates)
            if not candidates:
                log["search_error"] = response.get("code", "no_candidates")
            # Leave room to drill into linked terms or issue a more focused search.
            attempts = 0
            for entry in sorted(candidates, key=_reading_priority):
                if entry["url"] in self.access.seen or urlsplit(entry["url"]).hostname not in self.access.domains:
                    continue
                attempts += 1
                if read(entry) or attempts == 2 or self.access.counts["read"] >= 4:
                    break
        return log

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
            paths = _errors(args, self.specs[name]["parameters"])
            if paths:
                return self._failure("invalid_fields", "请对照本轮工具定义修正参数。", paths)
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
