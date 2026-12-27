"""V3 previews, memory changes and turn execution."""
from copy import deepcopy
import sqlite3
import time
from uuid import uuid4

from agent.auto_web import prepare_scope, isolate_auto_history
from model_manager import ModelManager
from agent.budget import DRAFT_SECONDS, REQUEST_SECONDS, REVISION_CALLS
from agent.v3 import memory
from agent.v3.demo import DemoClient, STEPS
from agent.v3.skills import skill_version
from agent.v3.sources import preview_access
from analysis_jobs import Cancelled
from conversations import HistoryError
from materials import preview_materials
from providers import deepseek, paratera
from storage.local import LocalSessions, _scope, _boolean, BUDGET, MAX_SESSION_BYTES
from storage.v3_store import V3Store, PNG
from web_tools import SEARCH_URL

PROVIDERS = {
    "deepseek": (deepseek, deepseek.DeepSeek, "DeepSeek"),
    "paratera": (paratera, paratera.Paratera, "并行科技"),
}


def _size(item):
    content = item["content"]
    if item["kind"] == "image":
        return (len(content) - len(PNG)) // 4 * 3 - content[-2:].count("=")
    return len(content.encode("utf-8"))


def _limit(session, extra=0):
    if session["saved"]:
        return
    total = sum(_size(item) for t in session["turns"] for item in t["sources"])
    total += sum(len(event.get(k, "").encode("utf-8")) for event in session.get("events", ())
                 for k in ("new", "old", "basis"))
    if total + extra > MAX_SESSION_BYTES:
        raise HistoryError(413, "临时会话材料超过 50 MiB，请删减材料、另开会话或主动保存。")


class V3Service(ModelManager, LocalSessions):
    contract = "v3"

    def __init__(self, data_dir, *, demo_only=False, key="", provider="deepseek",
                 clock=time.monotonic, client_factory=None, transport=None, history=None,
                 autosave=True, allow_web=True, allow_models=True, prefer_saved=False):
        if history is None:
            history = V3Store(data_dir / "conversations.sqlite3")
        super().__init__(history, clock, demo_only)
        self.allow_web = allow_web and not demo_only
        self.autosave = autosave
        if provider not in PROVIDERS:
            raise ValueError("请使用已登记的模型服务。")
        self.provider = provider
        self.key = "" if demo_only else key
        self.key_version = 0
        self.client_factory = client_factory
        self.transport = transport
        self.configure_models(data_dir, enabled=allow_models and not demo_only and not client_factory,
                              prefer_saved=prefer_saved)

    def config(self):
        adapter, _, label = PROVIDERS[self.provider]
        return self.model_config({"engine": self.contract, "contract_version": self.contract,
                "provider": self.provider, "provider_label": label,
                "demo_only": self.demo_only, "has_key": bool(self.key),
                "model": adapter.MODEL, "recipient": adapter.BASE_URL + "/chat/completions",
                "budget": dict(BUDGET), "demo_steps": deepcopy(STEPS),
                "autosave": self.autosave, "allow_web": self.allow_web,
                "skill_version": skill_version()})

    def set_key(self, key):
        with self.lock:
            if self.demo_only:
                raise HistoryError(403, "本机演练不接收密钥。")
            if self.custom_id:
                raise HistoryError(403, "请在模型配置中管理自定义密钥。")
            self.key = PROVIDERS[self.provider][0].create_connection(key).key if key != "" else ""
            self.key_version += 1
            for sid in self.sessions:
                self.previews.invalidate(sid)
            return self.config()

    def _client(self, demo):
        if demo:
            return DemoClient()
        if self.client_factory:
            return self.client_factory(False, self.key)
        if self.custom_id:
            return self.custom_client()
        adapter, client_type, _ = PROVIDERS[self.provider]
        return client_type(adapter.create_connection(self.key))

    def new(self, *, temporary=False):
        if type(temporary) is not bool:
            raise ValueError("请确认是否使用临时会话。")
        with self.lock:
            self.reap()
            session = dict(id=uuid4().hex, saved=False, legacy=False, revision=0, turns=[],
                           contract_version=self.contract)
            if temporary or not self.autosave:
                session["temporary"] = True
            memory.init(session)
            self.sessions[session["id"]] = (session, self.clock())
            return deepcopy(session)

    def _persist(self, old, updated):
        try:
            self.history.write(old, updated)
        except sqlite3.Error:
            raise HistoryError(503, "写入本机历史失败，本次修改未保存。请检查存储空间。") from None

    def tasks(self, identifier):
        session = self.read(identifier)
        return {"active_task": session.get("active_task"), "revision": session["revision"],
                "tasks": [{k: t[k] for k in ("id", "revision", "title", "scope")}
                          for t in session.get("tasks", {}).values()]}

    def task_memory(self, identifier, tid):
        session = self.read(identifier)
        if tid not in session.get("tasks", {}):
            raise HistoryError(404, "本会话中没有这个任务。")
        return {"task": session["tasks"][tid], "revision": session["revision"],
                "events": [e for e in session["events"] if e["task_id"] == tid]}

    def _local_action(self, data, action):
        with self.lock:
            # Explicit user edits supersede a running draft, including an outstanding approval.
            session = self._current(data, ending=True)
            if session.get("contract_version") != self.contract or session["legacy"]:
                raise HistoryError(409, "旧版历史仅可查看。")
            updated = deepcopy(session)
            action(updated, data)
            _limit(updated)
            response = self._commit(session, updated)
            self.jobs.forget(session["id"])
            return response

    def select_task(self, data):
        return self._local_action(data, memory.select_task)

    def change_memory(self, data):
        return self._local_action(data, memory.change)

    def preview(self, data):
        with self.lock:
            session = self._current(data)
            sid = session["id"]
            self.previews.invalidate(sid)
            demo = _boolean(data, "demo", True)
            config = self.config()
            if not demo and (self.demo_only or not config["has_key"]):
                raise HistoryError(403, "请先在真实模式配置对应服务的 API Key。")
            scope = _scope(data.get("scope", {}))
            if (demo or not self.allow_web) and scope["web"]:
                raise ValueError("当前模式不启用外部搜索。")
            mode = data.get("mode", "normal")
            if mode not in ("normal", "switch", "after") or "correction" in data:
                raise ValueError("请先在任务记忆中确认更正，再重新预览。")
            if "include_history" in data:
                raise ValueError("请逐轮选择允许使用的历史材料。")
            message, materials = preview_materials(data)
            if materials and not message.strip():
                message = "请核对附件里的订阅价格、续费、取消和退款条件，说明影响选择的限制并标出依据。"
            scope = prepare_scope(data, scope, message, demo=demo, allow_web=self.allow_web)
            _limit(session, len(message.encode("utf-8")) + sum(map(_size, materials)))
            recipient = "本机模拟，不外发" if demo else config["recipient"]
            model = DemoClient.model if demo else config["model"]
            profile_id = "" if demo else config.get("custom_id", "")
            params = {**data, "message": message, "mode": mode, "demo": demo, "recipient": recipient,
                      "model": model, "profile_id": profile_id}
            params = isolate_auto_history(session, params, scope)
            view = memory.view(session, params, materials, scope)
            draft = {**view, "id": sid, "contract_version": self.contract, "engine": self.contract,
                     "message": message, "demo": demo, "scope": scope,
                     "autosave": not session.get("temporary", False),
                     "model": model, "recipient": recipient, "profile_id": profile_id,
                     "materials": [{k: v for k, v in item.items() if k != "content"} for item in materials],
                     "review_model": model, "review_recipient": recipient,
                     "fast_review": not demo and bool(config.get("fast_review")),
                     "search_recipient": SEARCH_URL if scope["web"] or scope.get("auto") else "",
                     "skill_version": config["skill_version"], "budget": config["budget"]}
            if scope.get("auto") and config.get("cloud_model", {}).get("mode") != "hosted":
                # Only the person supplying the key can opt into extra requests.
                draft["budget"] = {**draft["budget"], "revision_extension": REVISION_CALLS}
            if (not demo and self.custom_id and not config.get("images") and
                    any(d.get("kind") == "image" for d in draft["documents"])):
                raise ValueError("当前模型未启用图片输入，请切换模型或取消选中图片。")
            draft["access"] = preview_access(draft)
            grant = self.previews.issue(sid, session["revision"], (self.key_version, config), draft)
            return {**deepcopy(draft), **grant}

    def start(self, data):
        from agent.v3.runtime import run_turn
        with self.lock:
            session = self._current(data)
            sid, revision = session["id"], session["revision"]
            if set(data) != {"id", "revision", "preview_id", "consent"}:
                self.previews.invalidate(sid)
                raise ValueError("修改材料后请重新预览。")
            binding = self.key_version, self.config()
            draft = self.previews.consume(sid, revision, binding, data["preview_id"], consent=data["consent"])
            client = self._client(draft["demo"])

            def work(control):
                started = control.job["started_at"]

                def guard():
                    with self.lock:
                        control.guard()
                        self.reap()
                        if (self.sessions.get(sid, (None,))[0] is not session
                                or binding != (self.key_version, self.config())
                                or session["saved"] and self.history.revision(sid) != revision):
                            raise Cancelled()

                def approve(request):
                    guard()
                    if not draft["search_recipient"] or draft["demo"] or not self.allow_web:
                        return False
                    remaining = max(0, started + draft["budget"]["seconds"] - self.clock()
                                    - DRAFT_SECONDS - REQUEST_SECONDS)
                    result = control.approve(request, remaining)
                    guard()
                    return result

                def commit():
                    guard()
                    updated = deepcopy(session)
                    memory.commit(updated, draft, result)
                    # Only a committed turn can create a persistent conversation.
                    # A preview, an empty chat and a cancelled job leave no row.
                    if draft["autosave"]:
                        updated["saved"] = True
                    _limit(updated)
                    return self._commit(session, updated)

                guard()
                result = run_turn(client=client, draft=deepcopy(draft), progress=control.progress,
                                  guard=guard, approve=approve, clock=self.clock, started_at=started,
                                  transport=self.transport)
                return control.commit(commit)

            self.jobs.forget(sid)
            return self.jobs.submit(work, owner=sid)
