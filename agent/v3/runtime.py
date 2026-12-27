"""V3: an isolated reviewer, a single bounded revision and no business calculator."""
import json
import re
from time import monotonic

from agent.budget import Budget, BudgetExceeded, REVISION_CALLS, WEB_LIMITS
from analysis_jobs import Cancelled
from model_api import ModelError
from providers.deepseek import CompletionError
from .calculations import render
from .language import reply_language, wrong_language
from .skills import instructions, load_skills, skill_version
from .sources import Catalog, preview_access
from .tools import Toolbox, decode


STAGES = {"agent": "结合本轮原件调查", "draft": "整理已有依据", "review": "独立核对原问与证据",
          "repair": "按核验意见集中修订", "recheck": "重新核验修改后的答复"}
REVIEW = {"review", "recheck"}
DETAILS = ({"## 条款细节", "## 操作步骤"}, {"## Policy details", "## Steps"})


class _Stop(Exception):
    def __init__(self, code, text):
        self.code, self.text = code, text


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _answer_layout(text, refs):
    """Describe the proposed default view without changing the reviewed text."""
    if "##" not in text:
        return {}
    headings = []
    lines = re.split(r"\r\n?|\n", text)
    has_body = False
    for index, line in enumerate(lines):
        line = line.strip()
        if not line:
            continue
        if not line.startswith("#"):
            has_body = True
            continue
        if not has_body or line in headings or len(headings) >= 2:
            return {}
        if not headings:
            lead = "\n".join(lines[:index]).strip()
        headings.append(line)
        has_body = False
    if not headings or not has_body or not any(set(headings) <= titles for titles in DETAILS):
        return {}
    # If the answer cites evidence, keep a verified citation in the visible part.
    if refs and not any("〔" + ref["label"] + "〕" in lead for ref in refs):
        return {}
    return {"folded_headings": headings, "visible_answer": lead}


def _decision(text):
    """Only an unambiguous approval of the whole current draft can release it."""
    try:
        obj = decode(text)
        decision = obj.get("decision")
        issues = obj.get("issues", [])
        if (decision == "approve" and issues == []
                and set(obj) <= {"decision", "issues", "scope", "memory", "outcome"}
                and obj.get("scope", "full") == "full"
                and obj.get("outcome") in (None, "answered", "partial", "clarification")):
            return obj
        if decision in ("revise", "insufficient_evidence") and isinstance(issues, list) and issues:
            # A usable reviewer note can be plain text. Preserve every
            # substantive note for the writer rather than binding receipt IDs.
            notes = [item.get("problem") if isinstance(item, dict) else item for item in issues]
            if all(isinstance(note, str) and note.strip() for note in notes):
                return {"decision": decision, "issues": [
                    {k: v for k, v in item.items() if k in ("problem", "suggestion", "sources", "target", "kind")}
                    if isinstance(item, dict) else item for item in issues]}
    except ValueError:
        pass
    raise _Stop("review_invalid", "核验回执无效，本轮未发布新结论。")


def _changed_lines(before, after):
    """Bound the changed block without repeating evidence or interpreting prose."""
    old, new = before.splitlines(), after.splitlines()
    start = end = 0
    limit = min(len(old), len(new))
    while start < limit and old[start] == new[start]:
        start += 1
    while end < limit-start and old[-end-1] == new[-end-1]:
        end += 1
    return {"first_line": start+1, "old_lines": len(old)-start-end, "new_lines": len(new)-start-end}


class _Turn:
    def __init__(self, client, draft, progress, guard, approve, clock, started_at, transport):
        self.client, self.draft, self.progress, self.guard = client, draft, progress, guard
        self.language = reply_language(draft["message"])
        self.catalog = Catalog(draft)
        self.budget = Budget(clock=clock, started_at=started_at)
        self.skills = load_skills()
        if "skill_version" in draft and draft["skill_version"] != skill_version(self.skills):
            raise Cancelled()
        self.tools = Toolbox(self.catalog, draft, self.skills, guard, approve, self.budget, transport)
        self.tools.access.progress = progress
        self.history = []
        self.revision = 0
        self.phase = "agent"
        self.diagnostics = []

    def messages(self, phase, **extra):
        draft = self.draft
        packet = {"phase": phase, "mode": draft["mode"],
                  "turn": draft["number"], "scope": draft["scope"],
                  "documents": self.catalog.view(), "memory": draft["memory"], **extra}
        if self.language:
            packet["answer_language"] = self.language
        if incomplete := self.catalog.incomplete():
            packet["incomplete_sources"] = incomplete
        for field in ("same_subscription", "later_observation"):
            if field in draft:
                packet[field] = draft[field]
        access = self.tools.access
        if access.enabled:
            if phase == "agent":
                if access.terms:
                    packet["public_fields"] = access.terms
                if access.seeds:
                    packet["provided_links"] = access.seeds
            else:
                # A plan, a search result and a successfully read document are
                # different. The reviewer gets only the ledger and actual sources.
                packet["web_activity"] = {**access.counts, "pages_with_text": len(self.catalog.web),
                                          "denied": sorted(set(access.denied.values()))}
        # Keep the actual question after lengthy pages and earlier requests.
        # The layout is a writing target, never a truncation or release limit.
        packet["request"] = draft["message"]
        if phase not in REVIEW:
            packet["answer_format"] = {
                "lead": "按写作指引直接回答。核心信息、价格对比、风险及引用须在折叠区之前完整可见。",
                "optional_details": "简单问题、单项追问只写短答。多项规则再按以下标题各补一行，勿重复。",
                "## 条款细节": "只列具体例外或时限，带引用。",
                "## 操作步骤": "一个适用渠道 → 最短路径，带引用。",
            } if self.language == "zh" else {
                "lead": "Direct answer first. Cite the actual visible source ID using 〔…〕 even in English. "
                        "Include key risks such as pending charges. "
                        "Keep all requested comparisons visible above any optional details.",
                "optional_details": "For multiple rules only, add specific exceptions and one short path "
                                    "under the headings in the answer language. Avoid repeating facts.",
            }
        text = _json(packet)
        images = self.catalog.images()
        body = [{"type": "text", "text": text}, *images] if images else text
        policy = instructions(self.skills, phase, self.tools.access.enabled)
        if self.language:
            language = "English" if self.language == "en" else "Chinese"
            action = ("Check the answer is written in " if phase in REVIEW else "Write the answer in ")
            policy += ("\n" + action + language + ". The language of tools, sources and system instructions "
                       "does not determine the language of the answer. Respect explicit language requests.")
        return [{"role": "system", "content": policy},
                {"role": "user", "content": body}]

    def request(self, phase, messages, tools=(), *, reserve=None):
        self.phase = phase
        self.guard()
        self.progress(phase, STAGES[phase])
        self.guard()
        limits = self.budget.before(phase, messages, tools, review_messages=reserve)
        try:
            raw = self.client.complete(messages, tools=list(tools), json_mode=phase in REVIEW, **limits)
        except CompletionError as exc:
            self.budget.record({"usage": exc.usage})
            self.guard()
            why = "请求超时" if exc.code == "timeout" else "模型响应未完成"
            raise _Stop("provider_" + exc.code, why + "，已停止后续请求。") from None
        except (ModelError, OSError):
            self.budget.record({})
            self.guard()
            raise _Stop("provider_failure", "模型请求失败，请核对连接与认证设置。") from None
        self.budget.record(raw)
        self.guard()
        if self.budget.remaining() <= 0:
            raise _Stop("deadline", "处理超时，未发布新结论。")
        if self.budget.report()["usage_missing"]:
            self.diagnostics.append("usage_missing")
            if phase not in REVIEW:
                raise _Stop("usage_missing", "未收到用量，本轮停发，无法继续核验。")
        msg = raw["choices"][0]["message"]
        if msg.get("tool_calls"):
            if not tools:
                raise _Stop("unexpected_tool", "核验或收尾阶段收到工具调用，未执行。")
            if len(msg["tool_calls"]) + self.tools.calls > 32:
                raise _Stop("tool_limit", "本轮工具请求过多，未执行这批请求。")
        elif not isinstance(msg.get("content"), str) or not msg["content"].strip():
            raise _Stop("empty", "模型没有返回可用内容，本轮未发布。")
        elif any(0xD800 <= ord(c) <= 0xDFFF for c in msg["content"]):
            raise _Stop("invalid_text", "模型未返回有效文本，本轮未发布。")
        return msg

    def observe(self, msg):
        # The provider may need reasoning_content in its own tool continuation.
        # No field from this transcript is ever persisted or sent to the reviewer.
        self.history.append({k: msg[k] for k in ("content", "tool_calls", "reasoning_content")
                             if k in msg} | {"role": "assistant"})
        for call in msg["tool_calls"]:
            result = self.tools.call(call["function"])
            if self.tools.access.enabled and call is msg["tool_calls"][-1]:
                # Report available resources, never prescribe which source to use.
                result["web_remaining"] = {k: n - self.tools.access.counts[k] for k, n in WEB_LIMITS.items()}
                result["web_remaining"].update(self.budget.tool_rounds())
            self.history.append({"role": "tool", "tool_call_id": call["id"], "content": _json(result)})
        if self.tools.new_images:
            parts = self.catalog.images(sorted(self.tools.new_images))
            self.history.append({"role": "user", "content": parts})
            self.tools.new_images.clear()

    def compose(self):
        self.history = self.messages("agent")
        definitions = self.tools.definitions()
        while True:
            reserve = self.messages("review")
            plan = self.budget.assess("agent", self.history, definitions, review_messages=reserve)
            if self.tools.calls >= 32 or not plan["allowed"]:
                if self.catalog.incomplete():
                    reason = "tool_limit" if self.tools.calls >= 32 else plan["reason"]
                    if not self.budget.calls:
                        raise _Stop(reason, "本轮无法为未读材料预留调查和核验空间。请减少所选历史、缩短问题或只保留关键材料。")
                    self.diagnostics.append("investigation_stopped_" + reason)
                # Only the draft + review slots remain. Rebuild from the actual
                # source view instead of forwarding the private tool transcript.
                return self.request("draft", self.messages("draft"), reserve=reserve)["content"]
            msg = self.request("agent", self.history, definitions, reserve=reserve)
            if not msg.get("tool_calls"):
                return msg["content"]
            self.observe(msg)

    def verify(self, candidate):
        self.history = []
        context = {}
        bound = render(candidate)
        for revision, phase in enumerate(("review", "recheck"), 1):
            candidate = bound.text
            if bound.issues and "invalid_calculation" not in self.diagnostics:
                self.diagnostics.append("invalid_calculation")
            self.revision = revision
            refs, bad = self.catalog.citations(candidate)
            if bad:
                self.diagnostics.append("unavailable_citation")
            # The synchronous response belongs only to this immutable string
            # and the frozen, read-only catalog. No model-supplied draft ids.
            cited = {"user": [], "correction": [], "material": []}
            for ref in refs:
                role = ref["kind"] if ref["kind"] in ("user", "correction") else "material"
                cited[role].append(ref["label"])
            review_text = bound.review_text()
            fields = {**bound.review_fields(), "cited_sources": cited}
            # Report a structural gap. Only the reviewer can tell whether the
            # answer makes a source-dependent assertion or asks for clarification.
            if not refs and not bad and any(
                self.catalog.docs[key]["kind"] != "user" for key in self.catalog.seen
            ):
                fields["citation_check"] = (
                    "有已读材料，但答复没有引用。若对材料下结论，要求修订并链接实际依据；"
                    "仅澄清或说明缺证无需添加无关引用。"
                )
            layout = _answer_layout(review_text, refs)
            fields.update(layout)
            mismatch = wrong_language(candidate, self.language)
            if mismatch:
                fields["language_issue"] = self.language
                self.diagnostics.append("language_mismatch")
            review = self.messages(phase, candidate=review_text, citation_issues=bad, **fields, **context)
            decision = _decision(self.request(phase, review)["content"])
            if decision["decision"] == "approve" and not bad and not bound.issues and not mismatch:
                result = dict(answer=candidate, outcome=decision.get("outcome"), citations=refs,
                              review={"decision": "approve", "revision": revision})
                if layout:
                    result["review"]["fold_details"] = True
                if bound.entries:
                    result["calculations"] = bound.calculations()
                if isinstance(decision.get("memory"), dict):
                    result["memory"] = decision["memory"]
                elif "memory" in decision:
                    result["memory_status"] = "skipped"
                return result
            if revision == 2:
                if bound.issues:
                    raise _Stop("invalid_calculation", "修订后的算式仍无法核对，本轮未发布。")
                raise _Stop("recheck_rejected", "修订后的答复仍未通过核验，本轮没有发布新结论。")
            issues = decision.get("issues", [])
            if mismatch:
                issues = [*issues, {"problem": "回答语言与本轮提问不一致。",
                                    "suggestion": "Rewrite in English." if self.language == "en" else "改为中文短答。"}]
            if bad:
                issues = [*issues, {"problem": "引用了不可用或尚未读取的编号。", "labels": bad,
                                    "suggestion": "只能引用实际读过的材料，移除无法证实的说法。"}]
            if bound.issues:
                issues = [*issues, {"problem": " ".join(bound.issues),
                                    "suggestion": "原价直接引，推算用原始数字列式，未知量写在正文中。保留收费条件和例外。"}]
            msg = self.messages("repair", candidate=candidate, issues=issues,
                                cited_sources=cited, **bound.repair_fields())
            context = {"previous_candidate": review_text, "previous_issues": issues}
            # Account for both drafts and the first review before spending a
            # revision call. The final packet is priced again with the new text.
            reserve = self.messages("recheck", candidate=review_text, citation_issues=[],
                                    **fields, **context)
            access = self.tools.access
            if (access.planning and callable(access.approve) and not access.denied
                    and (access.counts["search"] or access.counts["read"])
                    and self.draft.get("budget", {}).get("revision_extension") == REVISION_CALLS):
                self.budget.request_revision(msg, reserve, self.confirm_revision)
            bound = render(self.request("repair", msg, reserve=reserve)["content"])
            context["change"] = _changed_lines(review_text, bound.review_text())

    def confirm_revision(self, missing):
        self.phase = "repair"
        self.guard()
        try:
            decision = self.tools.access.approve({
                "kind": "revision",
                "reason": "初稿尚未通过独立核验，剩余请求次数不够完成修订和复审。",
                "value": f"本轮已调用 {self.budget.calls} 次。需在原上限外追加 {missing} 次，"
                         f"本轮合计最多 {self.budget.calls + REVISION_CALLS} 次。"})
        except TimeoutError:
            decision = None
        self.guard()
        if decision is not True:
            raise _Stop("revision_timeout" if decision is None else "revision_declined",
                        "未获追加授权，已停止调用，未展示待修订的初稿。")
        return True

    def execute(self):
        try:
            result = self.verify(self.compose())
        except (_Stop, BudgetExceeded) as exc:
            code = exc.code if isinstance(exc, _Stop) else exc.reason
            reason = exc.text if isinstance(exc, _Stop) else "本轮已到预算或时限，未能完成核验。"
            if code == "call_limit" and self.phase == "repair":
                reason = "初稿需要修改，剩余调用次数不足以同时完成修订和复审，未展示未经核实的结论。"
            if code not in self.diagnostics:
                self.diagnostics.append(code)
            result = {"answer": STAGES[self.phase] + "时未完成。" + reason + "请查看本轮材料后决定是否再试。",
                      "outcome": "unavailable", "citations": [],
                      "review": {"decision": "unavailable", "revision": self.revision}}
        self.guard()
        if incomplete := self.catalog.incomplete():
            result["incomplete_sources"] = incomplete
            self.diagnostics.append("incomplete_sources")
        result.update(contract_version="v3", sources=self.catalog.web, read_sources=list(self.catalog.seen),
                      diagnostics=self.diagnostics, tool_errors=self.tools.errors,
                      usage={**self.budget.report(), "web": dict(self.tools.access.counts),
                             "tools": self.tools.calls, "http_sent": self.tools.access.http_sent,
                             "http_received": self.tools.access.http_received})
        return result


def run_turn(*, client, draft, progress, guard, approve, clock=monotonic, started_at=None, transport=None):
    """No mutable session state crosses this boundary."""
    return _Turn(client, draft, progress, guard, approve, clock, started_at, transport).execute()
