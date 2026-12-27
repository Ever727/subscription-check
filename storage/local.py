"""Temporary sessions, preview permissions and the saved-session lifecycle."""
from copy import deepcopy
from urllib.parse import urlsplit

from agent import budget
from agent.permissions import public_term
from analysis_jobs import AnalysisJobs
from conversations import HistoryError, conversation_id, CONVERSATION_CHANGED
from previews import PreviewStore
from web_tools import public_url


SESSION_TTL = 60 * 60
MAX_SESSION_BYTES = 50 * 1024 * 1024
BUDGET = {"calls": budget.MAX_CALLS, "output_tokens": budget.MAX_OUTPUT,
          "request_seconds": budget.REQUEST_SECONDS, "total_tokens": budget.MAX_TOKENS,
          "seconds": budget.MAX_SECONDS, "searches": budget.WEB_LIMITS["search"],
          "pages": budget.WEB_LIMITS["read"], "http_requests": budget.WEB_LIMITS["http"]}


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


class LocalSessions:
    def __init__(self, history, clock, demo_only):
        self.clock = clock
        self.history = history
        self.ready = False
        self.jobs = AnalysisJobs(clock=clock)
        self.lock = self.jobs.lock
        self.previews = PreviewStore(clock=clock)
        self.sessions = {}
        self.demo_only = demo_only

    def _database(self, create=False):
        if not self.ready and (create or self.history.path.exists()):
            self.history.initialize()
            self.ready = True
        return self.ready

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
            session = self.history.read_session(identifier)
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
            self._persist(old, updated)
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
            updated = {**session, "saved": True}
            updated.pop("temporary", None)
            return self._commit(session, updated)

    def end(self, data, *, delete=False):
        with self.lock:
            session = self._current(data, ending=True)
            if delete and session["saved"]:
                self.history.delete(session["id"], expected_revision=session["revision"])
            self._forget(session["id"])
            return {"deleted": delete or not session["saved"], "ended": True}

    def discard(self, data):
        token = data.get("preview_id")
        if not isinstance(token, str) or not token:
            raise ValueError("预览标识无效。")
        self.previews.invalidate(conversation_id(data.get("id")), token)
        return {"ok": True}
