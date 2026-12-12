"""Automatically saved conversations and one-use, versioned outbound previews."""

from copy import deepcopy
from pathlib import PurePath
from secrets import token_urlsafe
from threading import RLock
import json
import time

from conversations import HistoryError, CONVERSATION_CHANGED, attachment_info, conversation_id, turn_number
from exit_task import apply_review, render_context, summary_for_model, task_report, unique, explain_search_outcome
from materials import prepare_turn, FILE_TYPES, word_text
from model_api import turn_content
from web_scope import REGIONS
from evidence_scope import annotate_scope, display_evidence
from answer_writer import invalidate_reply
from conversation_context import input_context, followup_materials

SESSION_TTL = 60 * 60
PREVIEW_TTL = 5 * 60
MAX_PREVIEW_BYTES = 50 * 1024 * 1024


def retain_calculation_reviews(answer, previous):
    """Keep pending controls across decisions without reviving any old totals."""
    if previous.get("analysis_mode") != "model" or "reply" not in answer:
        return
    pending = previous.get("recalculation", {}).get("review_ids")
    if pending is None:
        sources = previous.get("reply", {}).get("sources", {})
        blocked = [sources[ref] for item in previous.get("calculations", [])
                   if item.get("status") == "needs_confirmation"
                   for ref in item.get("source_ids", []) if ref in sources]
        if not blocked:
            return
        # The writer can merge several fields from the same quoted paragraph
        # under one R id. Retain every matching review id, not just the first.
        identity = ("source", "url", "source_id", "turn", "quote", "scope_quote", "location")
        pending = set()
        for review in previous.get("reviews", []):
            evidence = review["evidence"]
            if not (evidence.get("requires_review") and (
                    evidence.get("method") in ("模型读图", "模型读文档")
                    or evidence.get("provenance") == "user_correction")):
                continue
            if any(source.get("id") == review["evidence_id"] or all(
                    evidence.get(key) == source.get(key) for key in identity) for source in blocked):
                pending.add(review["evidence_id"])
        if not pending:
            return
    remaining = [row["evidence_id"] for row in answer.get("reviews", []) if row["evidence_id"] in pending]
    answer["recalculation"] = {"review_ids": remaining}
    reply = answer["reply"]
    english = reply.get("language", "").startswith("en")
    if english or reply.get("language", "").startswith("zh"):
        if remaining:
            message = (f"Please check the remaining {len(remaining)} calculation input(s)." if english
                       else f"已更新依据。还有 {len(remaining)} 项计算依据需要核对。")
        else:
            message = ("The calculation inputs have been reviewed. Preview the question again to recalculate."
                       if english else "计算依据已核对。可预览原问题，确认发送后重新测算。")
        reply["paragraphs"] = [{"text": message, "citations": []}]


class Sessions:
    def __init__(self, history, clock=time.monotonic):
        self.history, self.clock = history, clock
        self.lock = RLock()
        self.sessions, self.previews = {}, {}
        self.retired = set()

    def reap(self):
        with self.lock:
            now = self.clock()
            for identifier, state in list(self.sessions.items()):
                if not state["saved"] and now - state["touched"] >= SESSION_TTL:
                    self._forget(identifier)
            for token, draft in list(self.previews.items()):
                if now >= draft["expires"]:
                    del self.previews[token]

    def _invalidate(self, identifier):
        for token, draft in list(self.previews.items()):
            if draft["id"] == identifier:
                del self.previews[token]

    def _forget(self, identifier):
        self.sessions.pop(identifier, None)
        self.retired.add(identifier)
        self._invalidate(identifier)

    def _get(self, identifier, create=False):
        self.reap()
        if identifier in self.retired:
            raise HistoryError(410, "这段会话已结束或过期，请新建会话。")
        state = self.sessions.get(identifier)
        if state is not None and state["saved"] and self.history.revision(identifier) != state["revision"]:
            self.sessions.pop(identifier)
            self._invalidate(identifier)
            state = None
        if state is None:
            try:
                state = {**self.history.snapshot(identifier), "saved": True}
            except HistoryError as error:
                if error.status != 404 or not create:
                    raise
                state = {"context": {}, "turns": [], "revision": 0, "saved": False}
            state.update(touched=self.clock(), busy=False)
            self.sessions[identifier] = state
        return state

    def _version(self, state, data):
        if type(data.get("revision")) is not int or data["revision"] != state["revision"]:
            raise HistoryError(409, CONVERSATION_CHANGED)
        if "after_turn" in data and turn_number(data["after_turn"], minimum=0) != len(state["turns"]):
            raise HistoryError(409, CONVERSATION_CHANGED)

    def preview(self, data, profile):
        identifier = conversation_id(data.get("conversation_id"))
        with self.lock:
            state = self._get(identifier, create=data.get("after_turn") == 0 and data.get("revision") == 0)
            self._version(state, data)
            if state["busy"]:
                raise HistoryError(409, "本次分析尚未完成，请等待或结束会话。")
            normalized = {key: deepcopy(data[key]) for key in ("message", "attachments", "update_kind", "scope") if key in data}
            if normalized.get("update_kind", "supplement") not in ("supplement", "correction", "result", "new_task"):
                raise ValueError("请选择材料用途。")
            scope = normalized.get("scope", {})
            if not isinstance(scope, dict) or any(k not in ("service", "channel", "plan", "region") or not isinstance(v, str) or len(v) > 80 for k, v in scope.items()):
                raise ValueError("请检查服务、渠道和套餐名称。")
            if scope.get("region") and scope["region"] not in REGIONS:
                raise ValueError("请从列表选择订阅地区，或直接在问题中说明。")
            if not isinstance(normalized.get("attachments", []), list):
                raise ValueError("附件格式有误。")
            for index, item in enumerate(normalized.get("attachments", []), 1):
                if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                    raise ValueError("附件格式有误。")
                item["name"] = f"attachment-{index}" + PurePath(item["name"]).suffix.lower()
            message, materials, attachments = prepare_turn(normalized, len(state["turns"]) + 1)
            for material in materials:
                if material.kind == "image" and not profile.images or material.suffix == ".pdf" and not profile.pdf:
                    raise ValueError("所选模型未启用对应的图片或 PDF 能力。")
            previous = input_context(state["context"], normalized)
            summary = summary_for_model(previous)
            content = turn_content(materials + followup_materials(previous, message), summary)
            purposes = {"supplement": "条款或补充材料", "correction": "更正之前的识别", "result": "本次操作后的结果页面", "new_task": "另一项订阅"}
            scope_text = "；".join(label + "：" + (scope.get(key) or "待确认") for key, label in (("service", "服务"), ("channel", "购买渠道"), ("plan", "套餐")))
            if scope.get("region"):
                scope_text += "；订阅地区：" + REGIONS[scope["region"]][0]
            content.insert(0, {"type": "input_text", "text": "用户指定的范围：" + scope_text + "\n本次材料用途：" + purposes[normalized.get("update_kind", "supplement")]})
            # DOCX is always converted locally; the preview and provider see exactly the same text.
            for part in content:
                if part["type"] == "input_file" and part["filename"].endswith(".docx"):
                    text = word_text(part["file_data"])
                    part.clear()
                    part.update(type="input_text", text=text)
            if len(json.dumps(content).encode()) > MAX_PREVIEW_BYTES:
                raise HistoryError(413, "本次待发送内容超过 50 MiB，请减少本轮材料。")
            token = token_urlsafe(32)
            self._invalidate(identifier)
            self.previews[token] = {"id": identifier, "state": state, "revision": state["revision"], "profile": profile,
                                    "payload": normalized, "content": content, "previous": deepcopy(state["context"]),
                                    "expires": self.clock() + PREVIEW_TTL}
            state["touched"] = self.clock()
            return {"preview_id": token, "revision": state["revision"], "saved": state["saved"],
                    "recipient": profile.endpoint, "model": profile.model, "label": profile.label,
                    "summary": summary, "content": content, "expires_in": PREVIEW_TTL}

    def cancel_preview(self, token):
        with self.lock:
            if isinstance(token, str):
                self.previews.pop(token, None)
        return {"cancelled": True}

    def consume(self, data, profile):
        if data.get("consent") is not True:
            raise ValueError("请先预览并确认要外发的材料。")
        with self.lock:
            self.reap()
            token = data.get("preview_id")
            draft = self.previews.pop(token, None) if isinstance(token, str) else None
            if not draft:
                raise HistoryError(409, "发送预览已失效或已使用，请重新预览。")
            state = self._get(draft["id"])
            if state is not draft["state"] or state["revision"] != draft["revision"] or profile != draft["profile"] or state["busy"]:
                raise HistoryError(409, "材料、模型或会话已更新，请重新预览。")
            state["busy"] = True
            state["touched"] = self.clock()
            return draft

    def failed(self, draft):
        with self.lock:
            if self.sessions.get(draft["id"]) is draft["state"]:
                draft["state"]["busy"] = False

    def _commit(self, identifier, state, updated):
        updated["revision"] = state["revision"] + 1
        updated["context"]["_revision"] = updated["revision"]
        updated["touched"] = self.clock()
        expected_revision = state["revision"] if state["saved"] else None
        self.history.write_snapshot(identifier, updated, expected_revision)
        updated["saved"] = True
        state.update(updated)
        self._invalidate(identifier)

    def append(self, draft, turn, label):
        with self.lock:
            state = self._get(draft["id"])
            if state is not draft["state"] or state["revision"] != draft["revision"]:
                raise HistoryError(409, "会话在分析期间已更新，本次旧结果没有写入。")
            item = {"number": len(state["turns"]) + 1, "message": turn.message, "model_label": label,
                    "answer": turn.answer, "pending_estimate": turn.pending_estimate,
                    "files": [(material.label, raw) for material, raw in turn.attachments]}
            updated = {**state, "context": deepcopy(turn.context), "turns": state["turns"] + [item], "busy": False}
            self._commit(draft["id"], state, updated)
            return {**self._public_turn(draft["id"], item), "revision": state["revision"], "saved": state["saved"]}

    def _public_turn(self, identifier, item):
        public = {key: deepcopy(item[key]) for key in ("number", "message", "model_label", "answer")} | {
            "attachments": [attachment_info(identifier, item["number"], i, name) for i, (name, _) in enumerate(item["files"], 1)]}
        if not public["answer"].get("task"):
            public["answer"]["task"] = task_report({"scope": {"service": public["answer"].get("service", "")}})
            public["answer"]["scope_notice"] = "这是旧版本记录，尚无独立的页面状态、权益和付款义务结论；新增项目按未知展示。"
        if public["answer"].get("answer_version", 0) < 3:
            for fact in public["answer"].get("facts", []):
                for value in fact.get("values", []):
                    value["sources"] = [annotate_scope(source) for source in value.get("sources", [])]
                    conditional = next((source for source in value["sources"] if source.get("conditional")), None)
                    if conditional:
                        value["text"] = display_evidence(value["text"], conditional, fact.get("field"))
            for review in public["answer"].get("reviews", []):
                review["evidence"] = annotate_scope(review["evidence"])
                review["value"] = display_evidence(review["value"], review["evidence"], review.get("field"))
        explain_search_outcome(public["answer"])
        return public

    def read(self, identifier):
        with self.lock:
            state = self._get(identifier)
            turns = [self._public_turn(identifier, item) for item in state["turns"]]
            if turns and turns[-1]["answer"].get("needs_review") and "reviews" not in turns[-1]["answer"]:
                # Older saved replies have a single confirmation gate and no evidence IDs.
                # Rebuild the latest reply's review controls without rewriting its original result.
                context = deepcopy(state["context"])
                context["findings"] = unique(context.get("findings", []))
                context["observations"] = unique(context.get("observations", []))
                reviewed, _ = render_context(context)
                turns[-1]["answer"]["reviews"] = reviewed["reviews"]
            return {"turns": turns,
                    "revision": state["revision"], "saved": state["saved"],
                    "expires_in": None if state["saved"] else max(0, int(SESSION_TTL - (self.clock() - state["touched"])))}

    def attachment(self, identifier, turn, position):
        with self.lock:
            state = self._get(identifier)
            try:
                name, raw = state["turns"][turn - 1]["files"][position - 1]
            except IndexError as error:
                raise HistoryError(404, "找不到这个附件。") from error
            return name, FILE_TYPES[PurePath(name).suffix.lower()][1], raw

    def review(self, data):
        identifier = conversation_id(data.get("conversation_id"))
        with self.lock:
            state = self._get(identifier)
            self._version(state, data)
            if not state["turns"] or data.get("turn") != len(state["turns"]):
                raise HistoryError(409, "请在最新一轮核对，以免修改过时结果。")
            context = deepcopy(state["context"])
            context["findings"] = unique(context.get("findings", []))
            context["observations"] = unique(context.get("observations", []))
            context = apply_review(context, data.get("decisions"))
            answer, pending = render_context(context)
            turns = deepcopy(state["turns"])
            invalidate_reply(answer, turns[-1]["answer"])
            retain_calculation_reviews(answer, turns[-1]["answer"])
            for key in ("search", "scope_notice", "material_notice", "analysis_process"):
                if key in turns[-1]["answer"]:
                    answer[key] = turns[-1]["answer"][key]
            explain_search_outcome(answer)
            turns[-1].update(answer=answer, pending_estimate=pending)
            self._commit(identifier, state, {**state, "context": context, "turns": turns})
            return {"answer": answer, "revision": state["revision"]}

    def save(self, data):
        identifier = conversation_id(data.get("conversation_id"))
        if data.get("confirmed") is not True:
            raise ValueError("请确认保存当前材料、结果及本次会话的后续内容。")
        with self.lock:
            state = self._get(identifier)
            self._version(state, data)
            if not state["turns"] or state["busy"]:
                raise HistoryError(409, "请等待分析完成后保存会话。")
            if not state["saved"]:
                updated = deepcopy(state)
                updated["revision"] += 1
                updated["context"]["_revision"] = updated["revision"]
                self.history.write_snapshot(identifier, updated)
                updated["saved"] = True
                state.update(updated)
                self._invalidate(identifier)
            return {"saved": True, "revision": state["revision"]}

    def end(self, data, *, delete=False):
        identifier = conversation_id(data.get("conversation_id"))
        with self.lock:
            state = self._get(identifier)
            self._version(state, data)
            if delete:
                self.history.delete(identifier)
            if state["saved"] and not delete:
                # Release the live state; a subsequent explicit reopen loads the saved snapshot.
                self.sessions.pop(identifier, None)
                self._invalidate(identifier)
            else:
                self._forget(identifier)
            return {"ended": True, "deleted": delete or not state["saved"]}
