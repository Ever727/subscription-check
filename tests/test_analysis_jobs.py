import threading
import time
import unittest
from unittest.mock import Mock

from analysis_jobs import AnalysisJobs
from conversations import HistoryError
from model_api import ModelError


class AnalysisJobsTest(unittest.TestCase):
    def finished(self, jobs, token):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            result = jobs.read(token)
            if result["status"] in ("complete", "cancelled", "error"):
                return result
            time.sleep(.005)
        self.fail("job did not finish")

    def test_cancelled_request_cannot_commit_a_late_result(self):
        jobs, entered, release = AnalysisJobs(), threading.Event(), threading.Event()
        save = Mock(return_value={"saved": True})
        def work(control):
            control.progress("reading", "正在读取协议")
            entered.set()
            release.wait(2)
            return control.commit(save)
        token = jobs.submit(work)["job_id"]
        self.assertTrue(entered.wait(1))
        self.assertEqual(jobs.read(token)["message"], "正在读取协议")
        self.assertEqual(jobs.cancel(token)["status"], "cancelling")
        release.set()
        self.assertEqual(self.finished(jobs, token)["status"], "cancelled")
        save.assert_not_called()

    def test_completed_job_cannot_be_relabelled_cancelled(self):
        jobs = AnalysisJobs()
        token = jobs.submit(lambda control: control.commit(lambda: {"saved": True}))["job_id"]
        self.assertEqual(self.finished(jobs, token)["result"], {"saved": True})
        self.assertEqual(jobs.cancel(token)["status"], "complete")

    def test_progress_log_is_ordered_deduplicated_bounded_and_copied(self):
        jobs = AnalysisJobs(clock=lambda: 10)
        def work(control):
            for index in range(80):
                control.progress("reading", "正在读取页面 " + str(index))
                control.progress("reading", "正在读取页面 " + str(index))
            snapshot = control.events()
            snapshot[0]["message"] = "changed copy"
            return control.commit(lambda: {"events": control.events()})
        result = self.finished(jobs, jobs.submit(work)["job_id"])
        self.assertEqual(len(result["events"]), 64)
        self.assertEqual(result["events"][0]["message"], "正在读取页面 16")
        self.assertEqual(result["events"][-1], {"stage": "reading", "message": "正在读取页面 79", "seconds": 0})
        self.assertEqual(result["events"], result["result"]["events"])
        self.assertNotIn("started_at", result)
        self.assertNotIn("updated_at", result)

    def test_capacity_includes_requests_waiting_for_cancellation(self):
        jobs, entered, release = AnalysisJobs(max_active=1), threading.Event(), threading.Event()
        def work(control):
            entered.set(); release.wait(2)
            control.progress("done", "done")
        token = jobs.submit(work)["job_id"]
        self.assertTrue(entered.wait(1))
        jobs.cancel(token)
        with self.assertRaises(HistoryError):
            jobs.submit(lambda _: {})
        release.set()
        self.assertEqual(self.finished(jobs, token)["status"], "cancelled")
        retry = jobs.submit(lambda control: control.commit(lambda: {}))["job_id"]
        self.assertEqual(self.finished(jobs, retry)["status"], "complete")

    def test_progress_check_stops_before_the_next_step(self):
        jobs, entered, release = AnalysisJobs(), threading.Event(), threading.Event()
        next_step = Mock()
        def work(control):
            entered.set(); release.wait(2)
            control.progress("searching", "继续搜索")
            next_step()
        token = jobs.submit(work)["job_id"]
        entered.wait(1); jobs.cancel(token); release.set()
        self.finished(jobs, token)
        next_step.assert_not_called()

    def test_internal_errors_do_not_leak_exception_contents(self):
        jobs = AnalysisJobs()
        def work(_):
            raise RuntimeError("private-value")
        token = jobs.submit(work)["job_id"]
        result = self.finished(jobs, token)
        self.assertEqual(result["status"], "error")
        self.assertNotIn("private-value", str(result))

    def test_provider_error_after_stop_is_reported_as_cancelled(self):
        jobs, entered, release = AnalysisJobs(), threading.Event(), threading.Event()
        def work(_):
            entered.set()
            release.wait(2)
            raise ModelError("provider failed")
        token = jobs.submit(work)["job_id"]
        self.assertTrue(entered.wait(1))
        jobs.cancel(token)
        release.set()
        self.assertEqual(self.finished(jobs, token)["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
