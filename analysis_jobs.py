"""Local, bounded analysis jobs with progress and cooperative cancellation."""

from copy import deepcopy
from secrets import token_urlsafe
from threading import Condition, RLock, Thread
import time

from conversations import HistoryError
from model_api import ModelError


class Cancelled(RuntimeError):
    pass


class Control:
    def __init__(self, jobs, job):
        self.jobs, self.job = jobs, job

    def progress(self, stage, message):
        with self.jobs.lock:
            if self.job["cancel_requested"]:
                raise Cancelled()
            self.jobs.record(self.job, stage, message)
            self.job.update(stage=stage, message=message, updated_at=self.jobs.clock())

    def events(self):
        with self.jobs.lock:
            return deepcopy(self.job["events"])

    def guard(self):
        with self.jobs.lock:
            if self.job["cancel_requested"]:
                raise Cancelled()

    def approve(self, request, timeout):
        """Return True/False for a decision, None on expiry. Stops raise Cancelled."""
        with self.jobs.changed:
            self.guard()
            if timeout <= 0:
                return None
            self.job.update(status="approval", approval={**request, "id": token_urlsafe(18)},
                            approval_deadline=self.jobs.clock() + timeout)
            try:
                self.jobs.changed.wait_for(
                    lambda: self.job["cancel_requested"] or "decision" in self.job,
                    timeout=timeout,
                )
                self.guard()
                decision = self.job.pop("decision", None)
                self.job["status"] = "running"
                messages = ({True: "已同意追加修订和复审。", False: "已停止本轮，未追加调用。"}
                            if request.get("kind") == "revision" else
                            {True: "已批准新增范围。", False: "已拒绝新增范围，继续使用原有资料。"})
                self.jobs.record(self.job, "approval", messages.get(decision, "审批已超时，未执行新增请求。"))
                return decision
            finally:
                self.job.pop("approval", None)
                self.job.pop("approval_deadline", None)

    def commit(self, callback):
        # Cancellation and history commit are serialized: a cancelled job can
        # never write a late result, nor can a committed job claim cancellation.
        with self.jobs.lock:
            if self.job["cancel_requested"]:
                raise Cancelled()
            result = callback()
            self.job.update(status="complete", stage="complete", message="分析完成。", result=result)
            return result


class AnalysisJobs:
    def __init__(self, *, clock=time.monotonic, max_active=2, ttl=900):
        self.clock, self.max_active, self.ttl = clock, max_active, ttl
        self.lock = RLock()
        self.changed = Condition(self.lock)
        self.jobs = {}
        self.active = 0

    def record(self, job, stage, message):
        events = job["events"]
        if events and events[-1]["stage"] == stage and events[-1]["message"] == message:
            return
        events.append({"stage": stage, "message": message,
                       "seconds": round(max(0, self.clock() - job["started_at"]), 1)})
        del events[:-64]

    def reap(self):
        with self.lock:
            for token, job in list(self.jobs.items()):
                if job["status"] in ("complete", "cancelled", "error") and self.clock() - job["updated_at"] >= self.ttl:
                    del self.jobs[token]
            completed = [key for key, value in self.jobs.items() if value["status"] in ("complete", "cancelled", "error")]
            for key in completed[:-30]:
                del self.jobs[key]

    def busy(self, owner):
        with self.lock:
            return any(job["owner"] == owner and job["status"] in ("running", "approval", "cancelling")
                       for job in self.jobs.values())

    def forget(self, owner):
        """Drop all cached output for this conversation, including in-flight jobs."""
        with self.changed:
            for token, job in list(self.jobs.items()):
                if job["owner"] == owner:
                    job["cancel_requested"] = True
                    del self.jobs[token]
            self.changed.notify_all()

    def submit(self, work, *, owner=None):
        with self.lock:
            self.reap()
            if self.active >= self.max_active:
                raise HistoryError(429, "已有分析正在进行，请稍后重试。")
            token = token_urlsafe(32)
            job = {"owner": owner, "status": "running", "stage": "queued", "message": "正在准备分析…",
                   "cancel_requested": False, "updated_at": self.clock(), "started_at": self.clock(), "events": []}
            self.record(job, "queued", job["message"])
            self.jobs[token] = job
            self.active += 1

        def run():
            control = Control(self, job)
            try:
                result = work(control)
                with self.lock:
                    if job["status"] != "complete":
                        if job["cancel_requested"]:
                            raise Cancelled()
                        job.update(status="complete", result=result, message="分析完成。")
            except Cancelled:
                with self.lock:
                    job.update(status="cancelled", message="已停止，本轮结果未写入历史。")
            except (ModelError, HistoryError) as error:
                with self.lock:
                    if job["cancel_requested"]:
                        job.update(status="cancelled", message="已停止，本轮结果未写入历史。")
                    else:
                        job.update(status="error", message=str(error), error_status=getattr(error, "status", 400))
            except Exception:
                with self.lock:
                    if job["cancel_requested"]:
                        job.update(status="cancelled", message="已停止，本轮结果未写入历史。")
                    else:
                        job.update(status="error", message="本轮分析未完成，请重试。", error_status=500)
            finally:
                with self.lock:
                    self.active -= 1
                    job["updated_at"] = self.clock()

        try:
            Thread(target=run, daemon=True).start()
        except RuntimeError:
            with self.lock:
                self.active -= 1
                self.jobs.pop(token, None)
            raise
        return {"job_id": token}

    def read(self, token):
        with self.lock:
            self.reap()
            job = self.jobs.get(token) if isinstance(token, str) else None
            if not job:
                raise HistoryError(404, "分析记录已过期或服务已重启。")
            return deepcopy({key: value for key, value in job.items()
                             if key not in ("owner", "decision", "approval_deadline", "cancel_requested",
                                            "updated_at", "started_at")})

    def decide(self, token, approval_id, allow):
        with self.changed:
            job = self.jobs.get(token) if isinstance(token, str) else None
            if (not job or job["status"] != "approval" or "decision" in job
                    or self.clock() >= job["approval_deadline"]
                    or job["approval"]["id"] != approval_id or type(allow) is not bool):
                raise HistoryError(409, "授权请求已变更，请核对后重试。")
            job["decision"] = allow
            job.pop("approval")
            job["status"] = "running"
            self.changed.notify_all()
            return {"ok": True}

    def cancel(self, token):
        with self.lock:
            self.read(token)
            job = self.jobs[token]
            if job["status"] in ("running", "approval", "cancelling"):
                job.update(cancel_requested=True, status="cancelling", message="正在停止，等待已发出的请求结束…")
                job.pop("approval", None)
                self.changed.notify_all()
            return self.read(token)
