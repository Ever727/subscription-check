"""Local, bounded analysis jobs with progress and cooperative cancellation."""

from copy import deepcopy
from secrets import token_urlsafe
from threading import RLock, Thread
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

    def commit(self, callback):
        # Cancellation and history commit are serialized: a cancelled job can
        # never write a late result, nor can a committed job claim cancellation.
        with self.jobs.lock:
            if self.job["cancel_requested"]:
                raise Cancelled()
            result = callback()
            self.job.update(status="complete", stage="complete", message="分析完成，已保存到历史。", result=result)
            return result


class AnalysisJobs:
    def __init__(self, *, clock=time.monotonic, max_active=2, ttl=900):
        self.clock, self.max_active, self.ttl = clock, max_active, ttl
        self.lock = RLock()
        self.jobs = {}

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

    def forget_conversation(self, identifier):
        """Revoke progress tokens and drop cached replies on history deletion."""
        with self.lock:
            for token, job in list(self.jobs.items()):
                if job.get("conversation_id") != identifier:
                    continue
                if job["status"] in ("running", "cancelling"):
                    # Keep the capacity slot until the in-flight call returns.
                    job.update(cancel_requested=True, forgotten=True, status="cancelling",
                               events=[], message="")
                else:
                    del self.jobs[token]

    def submit(self, work, *, conversation_id=None):
        with self.lock:
            self.reap()
            if sum(job["status"] in ("running", "cancelling") for job in self.jobs.values()) >= self.max_active:
                raise HistoryError(429, "已有分析正在进行，请稍后重试。")
            token = token_urlsafe(32)
            job = {"conversation_id": conversation_id, "status": "running", "stage": "queued", "message": "正在准备分析…",
                   "cancel_requested": False, "updated_at": self.clock(), "started_at": self.clock(), "events": []}
            self.record(job, "queued", job["message"])
            self.jobs[token] = job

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
            except (ValueError, ModelError, HistoryError) as error:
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
                    job["updated_at"] = self.clock()
                    if job.get("forgotten"):
                        self.jobs.pop(token, None)

        Thread(target=run, daemon=True).start()
        return {"job_id": token}

    def read(self, token):
        with self.lock:
            self.reap()
            job = self.jobs.get(token) if isinstance(token, str) else None
            if not job or job.get("forgotten"):
                raise HistoryError(404, "分析记录已过期或服务已重启，请从历史会话查看结果。")
            return deepcopy({key: value for key, value in job.items() if key not in ("cancel_requested", "updated_at", "started_at", "conversation_id")})

    def cancel(self, token):
        with self.lock:
            self.read(token)
            job = self.jobs[token]
            if job["status"] in ("running", "cancelling"):
                job.update(cancel_requested=True, status="cancelling", message="正在停止，等待已发出的请求结束…")
            return self.read(token)
