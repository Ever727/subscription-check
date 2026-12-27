"""An isolated V3 instance per browser. No access to local profiles or disk history."""

from threading import BoundedSemaphore, Lock
import time

from analysis_jobs import AnalysisJobs
from conversations import HistoryError
from storage.v3 import V3Service
from trial_server import MemoryHistory
from .models import MAX_OUTPUT, VisitorModels


MIB = 1024 * 1024
UPLOAD_LIMIT = 8 * MIB
VISITOR_LIMIT = 24 * MIB
NOTICE = ("预览时所选材料已提交试用服务器。对话、附件和个人模型密钥仅保存在试用服务器内存中，"
          "空闲两小时或服务重启后清除。已发给外部服务的内容无法撤回。")


class Capacity:
    """Bound retained input across previews and histories, separately from job limits."""
    def __init__(self, parallel=3, max_bytes=96 * MIB):
        self.slots = BoundedSemaphore(parallel)
        self.limit = max_bytes
        self.used = 0
        self.lock = Lock()

    def adjust(self, delta):
        with self.lock:
            if delta > 0 and self.used + delta > self.limit:
                raise HistoryError(503, "试用服务器的材料空间暂时已满，请稍后再试。")
            self.used += delta

    def acquire(self):
        if not self.slots.acquire(blocking=False):
            raise HistoryError(429, "试用服务器正在处理其他请求，请稍后再试。")


class PublicJobs(AnalysisJobs):
    def __init__(self, capacity, clock, aborted):
        super().__init__(clock=clock, max_active=1, ttl=300)
        self.capacity = capacity
        self.aborted = aborted

    def submit(self, work, *, owner=None):
        # Hold a slot until the worker exits, even after cancellation, deleting
        # a chat, closing the tab or clearing a visitor's cookie.
        self.capacity.acquire()

        def guarded(control):
            try:
                return work(control)
            except Exception:
                with self.lock:
                    self.aborted(owner)
                raise
            finally:
                self.capacity.slots.release()

        try:
            return super().submit(guarded, owner=owner)
        except Exception:
            self.capacity.slots.release()
            raise


class Visitor(V3Service):
    def __init__(self, visitor_id, settings, capacity, *, clock=time.monotonic, allow_web=True, transport=None):
        super().__init__(None, history=MemoryHistory(), allow_models=False, allow_web=allow_web,
                         clock=clock, transport=transport)
        self.jobs = PublicJobs(capacity, clock, self.aborted)
        self.lock = self.jobs.lock
        self.ready = True
        self.visitor_id = visitor_id
        self.touched = clock()
        self.models = VisitorModels(settings)
        self.custom_id = self.models.config()["custom_id"]
        self.capacity = capacity
        self.pending = None
        self.retained = {}
        self.closed = False

    def config(self):
        # This exact object is bound to a preview. Volatile quota belongs only
        # in the browser response, never in the model/consent binding.
        info = super().config()
        info["budget"]["output_tokens"] = MAX_OUTPUT
        if not self.allow_web:
            info["budget"].update(searches=0, pages=0, http_requests=0)
        return {**info, **self.models.config(), "provider": "public", "demo_steps": [],
                "trial": False, "public_trial": True, "models_enabled": False,
                "storage_notice": NOTICE, "max_upload_bytes": UPLOAD_LIMIT}

    def _client(self, demo):
        if demo:
            raise HistoryError(403, "公开试用不提供本机演练。")
        return self.models.client()

    def select_model(self, data):
        if self.jobs.active:
            raise HistoryError(409, "请等待本轮分析结束再切换模型。")
        config = self.models.action("/api/cloud/model", data)
        self.custom_id = config["custom_id"]
        self.key_version += 1
        self.drop_preview()

    def new(self, *, temporary=False):
        if temporary is not False:
            raise HistoryError(400, "公开试用只在服务器内存中保存会话。")
        self.reap()
        if len(self.sessions) >= 24:
            drafts = [(t, sid) for sid, (s, t) in self.sessions.items()
                      if not s["saved"] and not self.jobs.busy(sid) and sid not in self.previews.pending]
            if not drafts:
                raise HistoryError(429, "会话数量达到上限，请先删除不需要的会话。")
            self._forget(min(drafts)[1])
        return super().new()

    def drop_preview(self):
        if self.pending:
            sid, size = self.pending
            self.previews.invalidate(sid)
            self.capacity.adjust(-size)
            self.pending = None

    def reap(self):
        # Public sessions share one visitor-level idle deadline. The local
        # launcher's shorter expiry would remove unsaved drafts prematurely.
        self.previews.reap()
        self.jobs.reap()
        if self.pending and self.pending[0] not in self.previews.pending:
            self.drop_preview()

    def _reserve(self, size):
        # Another conversation may have a pending preview while a job commits.
        pending = self.pending[1] if self.pending else 0
        if sum(map(sum, self.retained.values())) + pending + size > VISITOR_LIMIT:
            raise HistoryError(413, "试用材料空间不足，请删除不需要的历史会话。")
        self.capacity.adjust(size)

    def prepare(self, data, size):
        if not self.models.selected:
            raise HistoryError(403, "请先配置个人模型。")
        if data.get("demo", False) is not False:
            raise HistoryError(403, "公开试用不提供本机演练。")
        files = data.get("attachments", [])
        if not isinstance(files, list) or any(not isinstance(f, dict) or not isinstance(f.get("data"), str)
                                              for f in files):
            raise ValueError("请检查附件。")
        if sum(len(f["data"]) // 4 * 3 - f["data"][-2:].count("=") for f in files) > UPLOAD_LIMIT:
            raise HistoryError(413, "公开试用每轮附件合计最多 8 MiB。")
        self.drop_preview()
        # Include overhead for extracted text and stored results even on small inputs.
        size += 128 * 1024
        self._reserve(size)
        try:
            result = super().preview({**data, "demo": False})
        except Exception:
            self.capacity.adjust(-size)
            raise
        self.pending = (result["id"], size)
        return {**result, "storage_notice": NOTICE, "cloud_mode": self.models.mode}

    def launch(self, data, usage, ip):
        mode = self.models.mode
        if not self.pending or self.pending[0] != data.get("id"):
            raise HistoryError(409, "预览已失效，请重新预览。")
        quota = usage.reserve(self.visitor_id, ip, mode)
        try:
            result = super().start(data)
        except Exception:
            usage.refund(self.visitor_id, ip, mode)
            self.drop_preview()
            raise
        sid, size = self.pending
        self.pending = None
        self.retained.setdefault(sid, []).append(size)
        return {**result, "quota": quota}

    def _commit(self, old, updated):
        # Control.commit holds the visitor lock. Charge fetched text once, before
        # history persistence, to the same reservation released by aborted/end.
        if len(updated["turns"]) > len(old["turns"]):
            size = sum(len(source["content"].encode("utf-8"))
                       for source in updated["turns"][-1]["sources"] if source["kind"] == "web")
            if size:
                reserved = self.retained[old["id"]]
                self._reserve(size)
                reserved[-1] += size
        return super()._commit(old, updated)

    def aborted(self, sid):
        # Only one worker per visitor. Deletion/clear may already have
        # released the whole chat while an external request was finishing.
        if self.retained.get(sid):
            self.capacity.adjust(-self.retained[sid].pop())
            if not self.retained[sid]:
                self.retained.pop(sid)

    def end(self, data, *, delete=False):
        result = super().end(data, delete=delete)
        if result["deleted"]:
            self.capacity.adjust(-sum(self.retained.pop(data["id"], [])))
        self.reap()
        return result

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            self.drop_preview()
            for sid in list(self.sessions):
                self._forget(sid)
            self.capacity.adjust(-sum(map(sum, self.retained.values())))
            self.retained.clear()
            self.models.personal = None
            self.history.db.close()
