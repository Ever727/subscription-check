"""Local service state. A single lock serializes grants, version changes and commits."""

from copy import deepcopy
import time
from urllib.parse import urlsplit
from uuid import uuid4

from agent import budget
from agent.state import CONTRACT, R2, R3, REVISIONS, apply_changes, rebuild
from agent.permissions import public_term
from analysis_jobs import AnalysisJobs, Cancelled
from conversations import ConversationStore, HistoryError, conversation_id, CONVERSATION_CHANGED
from materials import preview_materials
from previews import PreviewStore
from providers import deepseek
from storage.history import history_for, material_size, restore, snapshot
from storage.task_view import preview_task
from web_tools import public_url, SEARCH_URL


SESSION_TTL = 60 * 60
MAX_SESSION_BYTES = 50 * 1024 * 1024
BUDGET = {"calls": budget.MAX_CALLS, "output_tokens": budget.MAX_OUTPUT,
          "request_seconds": budget.REQUEST_SECONDS, "total_tokens": budget.MAX_TOKENS,
          "seconds": budget.MAX_SECONDS, "searches": 2, "pages": 4, "http_requests": 12}


def _boolean(data, key, default=False):
    value = data.get(key, default)
    if type(value) is not bool:
        raise ValueError("请核对本轮授权选项。")
    return value


def _domain(name):
    if not isinstance(name, str) or len(name) > 253 or not name.isascii():
        raise ValueError("请输入公开网站的完整域名。")
    host = urlsplit(public_url("https://" + name)).hostname
    if name.lower() != host:
        raise ValueError("请仅填写网站域名，不含协议、端口或路径。")
    return host


def _scope(data):
    if not isinstance(data, dict):
        raise ValueError("请核对本轮公开范围。")
    scope = {"web": _boolean(data, "web")}
    for name in ("service", "region", "channel", "plan"):
        term = data.get(name, "")
        scope[name] = public_term(term) if term != "" else ""
    for name, validate in (("topics", public_term), ("domains", _domain)):
        values = data.get(name, []) if scope["web"] else []
        if not isinstance(values, list) or len(values) > 8:
            raise ValueError("公开主题及网站域名分别最多填写 8 项。")
        scope[name] = list(dict.fromkeys(validate(value) for value in values))
    return scope


def _message(data, mode):
    text = data.get("message", "")
    if not isinstance(text, str):
        raise ValueError("消息格式不正确。")
    if mode == "correction":
        change = data.get("correction")
        if not isinstance(change, dict) or any(not isinstance(change.get(k), str) or
                not change[k].strip() for k in ("old", "new", "basis")):
            raise ValueError("更正需要原值、新值和依据或来源。")
        text = (text + "\n\n用户更正识别\n原值 " + change["old"] + "\n新值 " +
                change["new"] + "\n依据与来源 " + change["basis"]).strip()
    if mode == "after" and not _boolean(data, "same_subscription"):
        raise ValueError("请先确认操作后页面属于同一次订阅任务。")
    return text


def _select_client(demo, key):
    if demo:
        from agent.demo import DemoClient
        return DemoClient()
    return deepseek.DeepSeek(deepseek.create_connection(key))


class Service:
    def __init__(self, data_dir, *, demo_only=False, key="", clock=time.monotonic, runner=None,
                 billing=False, v25=False, client_factory=None, live_r2=False):
        if v25 and (demo_only or billing or not callable(client_factory)):
            raise ValueError("V2.5 当前仅供独立受控客户端验收。")
        if v25 not in (False, True, *REVISIONS) or live_r2 and v25 not in REVISIONS:
            raise ValueError("无效的受控协议版本。")
        self.v25 = bool(v25)
        self.contract = v25 if v25 in REVISIONS else CONTRACT if v25 else None
        self.live_r2 = live_r2
        self.client_factory = client_factory or _select_client
        self.clock = clock
        self.history = ConversationStore(data_dir / "conversations.sqlite3")
        self.ready = False
        self.jobs = AnalysisJobs(clock=clock)
        self.lock = self.jobs.lock
        self.previews = PreviewStore(clock=clock)
        self.sessions = {}
        self.demo_only = demo_only
        self.billing = billing
        self.key = "" if demo_only else key
        self.runner = runner
        self.key_version = 0

    def _database(self, create=False):
        if not self.ready and (create or self.history.path.exists()):
            self.history.initialize()
            self.ready = True
        return self.ready

    def config(self):
        if self.v25:
            if self.live_r2:
                return {"v25": True, "controlled": False, "contract_version": self.contract,
                        "billing": False, "demo_only": False, "has_key": True,
                        "model": deepseek.MODEL, "recipient": deepseek.BASE_URL + "/chat/completions",
                        "budget": dict(BUDGET)}
            return {"v25": True, "controlled": True, "contract_version": self.contract, "billing": False,
                    "demo_only": False, "has_key": True, "model": "本机脚本模型",
                    "recipient": "本机受控测试（不外发）", "budget": dict(BUDGET)}
        return {"demo_only": self.demo_only, "has_key": bool(self.key), "model": deepseek.MODEL,
                "billing": self.billing,
                "recipient": deepseek.BASE_URL + "/chat/completions", "budget": dict(BUDGET)}

    def set_key(self, key):
        with self.lock:
            if self.demo_only or self.v25:
                raise HistoryError(403, "本机演练不接收密钥。")
            self.key = deepseek.create_connection(key).key if key != "" else ""
            self.key_version += 1
            for identifier in self.sessions:
                self.previews.invalidate(identifier)
            return self.config()

    def new(self):
        with self.lock:
            self.reap()
            identifier = uuid4().hex
            session = {"id": identifier, "saved": False, "legacy": False, "revision": 0, "turns": []}
            if self.v25:
                session["contract_version"] = self.contract
            self.sessions[identifier] = (session, self.clock())
            return deepcopy(session)

    def list(self):
        with self.lock:
            return {"conversations": self.history.list() if self._database() else []}

    def _forget(self, identifier):
        self.previews.invalidate(identifier)
        self.jobs.forget(identifier)
        self.sessions.pop(identifier, None)

    def reap(self):
        with self.lock:
            now = self.clock()
            for identifier, (_, touched) in list(self.sessions.items()):
                if now - touched >= SESSION_TTL:
                    self._forget(identifier)
            self.previews.reap()
            self.jobs.reap()

    def _get(self, identifier):
        self.reap()
        conversation_id(identifier)
        session, _ = self.sessions.get(identifier, (None, 0))
        if session and session["saved"] and self.history.revision(identifier) != session["revision"]:
            self._forget(identifier)
            session = None
        if session is None:
            if not self._database():
                raise HistoryError(404, "临时会话已结束或已过期，请新建会话。")
            session = restore(identifier, self.history.snapshot(identifier), v25=self.contract or False)
        self.sessions[identifier] = (session, self.clock())
        return session

    def read(self, identifier):
        with self.lock:
            return deepcopy(self._get(identifier))

    def _current(self, data, *, ending=False):
        session = self._get(data.get("id"))
        if type(data.get("revision")) is not int or session["revision"] != data["revision"]:
            raise HistoryError(409, CONVERSATION_CHANGED)
        if not ending:
            if session["legacy"] or session.get("contract_version") != self.contract:
                raise HistoryError(409, "旧版历史仅可查看，请新建会话。")
            if self.jobs.busy(session["id"]):
                raise HistoryError(409, "请先停止或等待当前分析。")
        return session

    def _commit(self, old, updated):
        identifier = old["id"]
        updated["revision"] = old["revision"] + 1
        if updated["saved"]:
            self._database(create=True)
            self.history.write_snapshot(identifier, snapshot(updated), old["revision"] if old["saved"] else None)
        self.previews.invalidate(identifier)
        self.sessions[identifier] = (updated, self.clock())
        return deepcopy(updated)

    def save(self, data):
        with self.lock:
            session = self._current(data)
            if not session["turns"]:
                raise ValueError("请在有分析记录后保存。")
            if session["saved"]:
                return deepcopy(session)
            return self._commit(session, {**session, "saved": True})

    def end(self, data, *, delete=False):
        with self.lock:
            session = self._current(data, ending=True)
            if delete and session["saved"]:
                self.history.delete(session["id"], expected_revision=session["revision"])
            self._forget(session["id"])
            return {"deleted": delete or not session["saved"], "ended": True}

    def preview(self, data):
        with self.lock:
            session = self._current(data)
            identifier = session["id"]
            self.previews.invalidate(identifier)
            demo = _boolean(data, "demo", not self.v25)
            if self.v25 and demo:
                raise ValueError("本次受控验收不能切换为固定演练。")
            if not self.v25 and not demo and (self.demo_only or not self.key):
                raise HistoryError(403, "请先配置 DeepSeek API Key 或使用本地演练。")
            mode = data.get("mode", "normal")
            if mode not in ("normal", "switch", "correction", "after"):
                raise ValueError("请选择有效的材料用途。")
            scope = _scope(data.get("scope", {}))
            message = _message(data, "normal" if self.v25 else mode)
            if self.v25 and mode == "correction" and not message.strip():
                message = "请按本次更正核对。"
            message, materials = preview_materials({"message": message, "attachments": data.get("attachments", [])})
            if self.v25:
                if scope["web"]:
                    raise ValueError("本机受控验收未启用联网。")
                view = preview_task(session, data, mode, scope, materials)
                view.update(contract_version=self.contract, controlled=not self.live_r2)
            else:
                if "history_selection" in data:
                    raise ValueError("当前版本不支持按轮选择历史。")
                effective, history = history_for(session["turns"], scope, mode, demo, _boolean(data, "include_history"))
                if effective == "switch" and mode in ("correction", "after"):
                    raise ValueError("订阅范围或运行模式已改变，请先切换任务。")
                view = {"mode": effective, "history": history}
            if not session["saved"]:
                used = sum(material_size(t) for t in session["turns"])
                if used + material_size({**view, "message": message, "materials": materials}) > MAX_SESSION_BYTES:
                    raise HistoryError(413, "临时会话累计材料超过 50 MiB，请减少材料或新建会话。")
            model = self.config()
            draft = {"id": identifier, **view, "demo": demo, "message": message, "scope": scope,
                     "model": "本机演练" if demo else model["model"],
                     "recipient": "本机模拟，不外发" if demo else model["recipient"],
                     "search_recipient": SEARCH_URL if scope["web"] and not demo else "",
                     "billing": self.billing and not demo,
                     "budget": model["budget"], "materials": materials}
            grant = self.previews.issue(identifier, session["revision"], self.key_version, draft)
            return deepcopy({**draft, **grant})

    def discard(self, data):
        token = data.get("preview_id")
        if not isinstance(token, str) or not token:
            raise ValueError("预览标识无效。")
        self.previews.invalidate(conversation_id(data.get("id")), token)
        return {"ok": True}

    def start(self, data):
        with self.lock:
            session = self._current(data)
            identifier, revision = session["id"], session["revision"]
            if set(data) != {"id", "revision", "preview_id", "consent"}:
                self.previews.invalidate(identifier)
                raise ValueError("请先预览更改后的材料和授权。")
            draft = self.previews.consume(identifier, revision, self.key_version, data["preview_id"],
                                          consent=data["consent"])
            if draft.get("v25", False) != self.v25 or draft["billing"] != (self.billing and not draft["demo"]):
                raise ValueError("费用计算方式已变更，请重新预览。")
            binding = self.config()
            if self.v25 and any(draft[k] != binding[k] for k in
                                ("recipient", "model", "contract_version", "budget", "controlled")):
                raise ValueError("验收配置已变化，请重新预览。")
            version = self.key_version
            client = self.client_factory(draft["demo"], "" if self.v25 else self.key)
            runner = self.runner
            if runner is None and self.v25:
                if self.contract == R3:
                    from agent.runtime_r3 import run_turn
                elif self.contract == R2:
                    from agent.runtime_r2 import run_turn
                else:
                    from agent.runtime_v25 import run_turn
                runner = run_turn
            elif runner is None:
                from agent.runtime import run_turn
                runner = run_turn

            def work(control):
                turn_budget = budget.Budget(clock=self.clock, started_at=control.job["started_at"])

                def guard():
                    with self.lock:
                        control.guard()
                        self.reap()
                        if ((not draft["demo"] and (version != self.key_version or draft["billing"] != self.billing)) or
                                draft.get("v25", False) != self.v25 or self.v25 and binding != self.config() or
                                self.sessions.get(identifier, (None,))[0] is not session or
                                session["saved"] and self.history.revision(identifier) != revision):
                            raise Cancelled()

                def approve(request):
                    guard()
                    if not draft["scope"]["web"]:
                        return False
                    remaining = turn_budget.investigation_remaining()
                    if remaining <= 0:
                        return None
                    approved = control.approve(request, remaining)
                    guard()
                    return approved if turn_budget.investigation_remaining() > 0 else None

                def commit():
                    guard()
                    number = len(session["turns"]) + 1
                    turn = {k: draft[k] for k in ("message", "mode", "demo", "scope", "model", "materials")}
                    turn.update(number=number, result=result, history_size=len(draft["history"]))
                    if self.v25:
                        if (result.get("contract_version") != self.contract
                                or result["state"]["task_delta"]["task_id"] != draft["task_id"]
                                or result["state"]["task_delta"]["revision"] != draft["task_revision"] + 1):
                            raise HistoryError(409, CONVERSATION_CHANGED)
                        # Reject bad dependencies before either memory or SQLite advances.
                        state = rebuild(session["turns"], draft["task_id"])
                        apply_changes(state, result["state"]["task_delta"], draft["task_revision"])
                        turn.update({k: draft[k] for k in ("task_id", "user_source_id", "correction",
                                                         "same_subscription", "later_observation")})
                    if not session["saved"] and material_size(turn) + sum(
                            material_size(t) for t in session["turns"]) > MAX_SESSION_BYTES:
                        raise HistoryError(413, "本轮新增资料使临时会话超过 50 MiB，未追加结果。")
                    return self._commit(session, {**session, "turns": session["turns"] + [turn]})

                guard()
                inputs = {k: deepcopy(draft[k]) for k in ("message", "mode", "scope", "materials", "history")}
                if draft["billing"]:
                    inputs["billing"] = True
                if self.v25:
                    inputs["task"] = {k: deepcopy(draft[k]) for k in (
                        "task_id", "task_revision", "number", "user_source_id", "questions", "facts",
                        "correction", "same_subscription", "later_observation", "notices")}
                inputs["budget"] = turn_budget
                result = runner(client=client, progress=control.progress, guard=guard, approve=approve, **inputs)
                return control.commit(commit)

            self.jobs.forget(identifier)  # only the newest job is needed for browser polling
            return self.jobs.submit(work, owner=identifier)
