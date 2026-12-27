"""Service-level V3 tests. Public fixtures, temporary databases, no external requests."""
from base64 import b64encode
from http.client import HTTPConnection
import json
from pathlib import Path
from subprocess import run
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import sleep, monotonic
import unittest
from unittest.mock import patch

from app import LocalServer
from agent.v3.demo import STEPS
from conversations import HistoryError
from providers import deepseek, paratera
from storage.local import SESSION_TTL
from storage.v3 import V3Service

ROOT = Path(__file__).resolve().parents[1]


def ident(session):
    return {k: session[k] for k in ("id", "revision")}


def send(service, preview, status="complete"):
    grant = {k: preview[k] for k in ("id", "revision", "preview_id")}
    job = service.start({**grant, "consent": True})
    deadline = monotonic() + 4
    while monotonic() < deadline:
        result = service.jobs.read(job["job_id"])
        if result["status"] != "running":
            if result["status"] != status:
                raise AssertionError(str(result.get("message", result["status"])))
            return result["result"] if status == "complete" else result
        sleep(.005)
    raise AssertionError("job did not complete")


def fixture(session, index=0):
    record = STEPS[index]
    return {**ident(session), "demo": True, "message": record["message"],
            "history_selection": [1] if index == 1 else [],
            "attachments": [{"name": "private-file-name.txt",
                             "data": b64encode(record["material"].encode()).decode()}]}


def response(text, **extra):
    if isinstance(text, dict):
        text = json.dumps(text, ensure_ascii=False)
    return {"choices": [{"message": {"role": "assistant", "content": text, **extra},
                         "finish_reason": "stop"}], "usage": {"total_tokens": 180}}


class ServiceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.service = V3Service(self.root, demo_only=True)

    def step(self, session, index=0):
        return send(self.service, self.service.preview(fixture(session, index)))

    def test_demo_uses_real_preview_and_review_without_any_real_request(self):
        with patch("model_api.ModelClient.request", side_effect=AssertionError):
            first = self.step(self.service.new(temporary=True))
            result = first["turns"][0]["result"]
            self.assertEqual(result["outcome"], "partial")
            self.assertIn("3 × 16 = 48 元", result["answer"])
            self.assertEqual(result["calculations"], [{"expression": "3*16", "value": "48.00"}])
            self.assertNotIn("{{calc", result["answer"])
            self.assertEqual(result["memory_status"], "updated")
            preview = self.service.preview(fixture(first, 1))
            self.assertEqual(preview["recipient"], preview["review_recipient"])
            self.assertEqual({x["id"] for x in preview["documents"]}, {"U1","E1","U2","E2"})
            self.assertNotIn("private-file-name", json.dumps(preview))
            result = send(self.service, preview)["turns"][-1]["result"]
            self.assertEqual(result["review"]["decision"], "approve")
            self.assertEqual(result["outcome"], "answered")
            self.assertIn("3 × 16 + 5 × 27 = 183 元", result["answer"])
            self.assertIn("5 × 27 = 135 元", result["answer"])
            self.assertNotIn("{{calc", result["answer"])
            self.assertCountEqual(result["calculations"], [
                {"expression": "3*16+5*27", "value": "183.00"},
                {"expression": "3*16", "value": "48.00"},
                {"expression": "5*27", "value": "135.00"},
            ])
            self.assertEqual({r["label"] for r in result["citations"]}, {"U1","E1","E2"})
            self.assertFalse(self.service.history.path.exists())

    def test_selection_correction_is_local_atomic_and_does_not_revive_a_price(self):
        s = self.service
        session = self.step(self.step(s.new()), 1)
        sid, tid = session["id"], session["active_task"]
        grant = s.preview({**ident(session), "message": "再算一次"})
        updated = s.change_memory({**ident(session), "task_id": tid, "action": "correct",
                                   "source_id": "E2", "old": "27元", "new": "29元", "basis": "用户更正"})
        self.assertEqual(len(updated["turns"]), 2)
        with self.assertRaises(HistoryError):
            s.start({**ident(updated), "preview_id": grant["preview_id"], "consent": True})
        args = {**ident(updated), "message": "请继续", "history_selection": [1,2]}
        selected = s.preview(args)
        self.assertIn("29元", str(selected["documents"]))
        withheld = s.preview({**args, "correction_selection": []})
        self.assertNotIn("29元", str(withheld))
        for preview in (selected, withheld):
            for old in ("27元", "5*27", "5 × 27", "183.00", "183 元"):
                self.assertNotIn(old, str(preview))
        newer = s.select_task({**ident(updated), "title": "其他订阅"})
        with self.assertRaises(ValueError):
            s.preview({**ident(newer), "history_selection": [1], "message": "不同的任务"})
        old = s.select_task({**ident(newer), "task_id": tid})
        self.assertEqual(old["active_task"], tid)
        self.assertEqual(s.task_memory(sid, tid)["task"], old["tasks"][tid])
        self.assertEqual(len(s.tasks(sid)["tasks"]), 2)
        with self.assertRaises(HistoryError):
            s.task_memory(sid, "unknown")

    def test_incremental_storage_reopen_attachments_correction_revoke_delete(self):
        s = self.service
        session = self.step(s.new())
        saved = s.save(ident(session))
        sid = saved["id"]
        with s.history.connection() as con:
            con.execute("""CREATE TRIGGER freeze_v3 BEFORE DELETE ON v3_turns BEGIN
                           SELECT RAISE(ABORT, 'old turn deleted'); END""")
        saved = self.step(saved, 1)
        saved = s.change_memory({**ident(saved), "task_id": saved["active_task"], "action": "correct",
                                 "source_id": "E2", "old": "27元", "new": "29元", "basis": "再次核对"})
        png = (ROOT / "docs/acceptance/images/02-closed.png").read_bytes()
        saved = send(s, s.preview({**ident(saved), "message": "核对",
                                    "attachments": [{"name":"fixture.png", "data": b64encode(png).decode()}]}))
        s.end(ident(saved))
        opened = V3Service(self.root, demo_only=True)
        reopened = opened.read(sid)
        self.assertEqual(reopened, saved)
        cost = reopened["turns"][1]["result"]
        self.assertIn("3 × 16 + 5 × 27 = 183 元", cost["answer"])
        self.assertNotIn("{{calc", cost["answer"])
        self.assertIn({"expression": "3*16+5*27", "value": "183.00"}, cost["calculations"])
        restored = opened.change_memory({**ident(saved), "task_id": saved["active_task"],
                                         "action": "revoke", "event_id": saved["events"][0]["id"]})
        self.assertEqual(V3Service(self.root).read(sid), restored)
        with s.history.connection() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM v3_sources WHERE content=?", (png,)).fetchone()[0], 1)
            self.assertNotIn("data:image/", str(con.execute("SELECT payload FROM v3_turns").fetchall()))
            con.execute("DROP TRIGGER freeze_v3")
        opened.end(ident(restored), delete=True)
        self.assertEqual(s.list()["conversations"], [])
        with s.history.connection() as con:
            for table in ("sessions","tasks","turns","sources","events"):
                self.assertEqual(con.execute("SELECT count(*) FROM v3_"+table).fetchone()[0], 0)
        with self.assertRaises(HistoryError):
            s.read(sid)

    def test_failed_optional_note_does_not_discard_answer_or_advance_old_summary(self):
        s = self.service
        first = s.save(ident(self.step(s.new())))
        with s.history.connection() as db:
            db.execute("""CREATE TRIGGER bad_note BEFORE UPDATE ON v3_tasks
                          WHEN instr(NEW.state, '已补齐') > 0 BEGIN
                          SELECT RAISE(FAIL, 'optional notes rejected'); END""")
        second = self.step(first, 1)
        self.assertEqual(V3Service(self.root).read(first["id"]), second)
        result = second["turns"][-1]["result"]
        self.assertEqual(result["memory_status"], "skipped")
        self.assertIn("183", result["answer"])
        task = second["tasks"][second["active_task"]]
        self.assertEqual(len(task["facts"]), 2)
        self.assertEqual((task["summary"], task["open_questions"]), ("", ["标准月费是多少？"]))
        self.assertEqual(result["memory_changes"]["open_questions"], "retained")
        self.assertEqual(task["question_groups"][0]["turn"], 1)

    def test_stale_summary_is_local_after_restart_and_pending_groups_survive(self):
        service = self.service
        state = self.step(self.step(service.new()), 1)
        current = state["tasks"][state["active_task"]]
        self.assertIn("已补齐", current["summary"])
        # The rehearsal returns an approval without a memory proposal for this question.
        check = service.preview({**ident(state), "message": "还有什么需要确认？",
                                 "demo": True, "history_selection": [1, 2]})
        state = service.save(ident(send(service, check)))
        reopened = V3Service(self.root, demo_only=True)
        restored = reopened.read(state["id"])
        task = restored["tasks"][restored["active_task"]]
        self.assertEqual(task["previous_summary"]["text"], current["summary"])
        self.assertFalse(task["summary"])
        self.assertEqual(restored["turns"][-1]["result"]["memory_status"], "stale")
        p = reopened.preview({**ident(restored), "message": "再核对", "demo": True,
                              "history_selection": [1, 2, 3]})
        self.assertNotIn("已补齐", json.dumps(p, ensure_ascii=False))
        self.assertNotIn("captured_at", json.dumps(p))
        state = send(reopened, reopened.preview(fixture(reopened.new())))
        saved = reopened.save(ident(state))
        fresh = V3Service(self.root, demo_only=True)
        again = fresh.read(saved["id"])
        task = again["tasks"][again["active_task"]]
        self.assertEqual(task["question_groups"][0]["items"], ["标准月费是多少？"])
        result = fresh.change_memory({**ident(again), "task_id": task["id"], "task_revision": task["revision"],
                                      "action": "dismiss_questions", "turn": 1})
        final = V3Service(self.root, demo_only=True).read(result["id"])
        self.assertEqual(final["tasks"][task["id"]]["open_questions"], [])
        self.assertTrue(final["turns"][0]["sources"][0]["captured_at"])

    def test_images_once_per_preview_and_no_implicit_search_authorization(self):
        s = self.service
        png = b64encode((ROOT / "docs/acceptance/images/01-active.png").read_bytes()).decode()
        data = {**ident(s.new()), "scope": {"region": "香港"}, "message": "核对",
                "attachments": [{"name": "image.png", "data": png}]}
        preview = s.preview(data)
        self.assertEqual(json.dumps(preview).count(png), 1)
        session = send(s, preview)
        followup = {**ident(session), "message": "歌单呢？"}
        self.assertNotIn("香港", str(s.preview(followup)))
        draft = s.preview({**followup, "history_selection": [1]})
        self.assertEqual(json.dumps(draft).count(png), 1)
        self.assertEqual(draft["memory"]["scope"], {"region": "香港"})
        self.assertFalse(draft["scope"]["web"])
        self.assertEqual(draft["scope"]["region"], "")

    def test_failed_save_and_stale_writer_leave_previous_state(self):
        s = self.service
        first = s.save(ident(self.step(s.new())))
        stale = V3Service(self.root)
        stale.read(first["id"])
        with s.history.connection() as db:
            db.execute("""CREATE TRIGGER deny BEFORE INSERT ON v3_sources BEGIN
                          SELECT RAISE(ABORT, 'failed'); END""")
        failed = send(s, s.preview(fixture(first, 1)), "error")
        self.assertEqual(failed["error_status"], 503)
        self.assertEqual(V3Service(self.root).read(first["id"]), first)
        updated = s.select_task(ident(first))
        with self.assertRaises(HistoryError):
            stale.select_task(ident(first))
        with self.assertRaises(HistoryError):
            stale.history.write(first, {**first, "revision": first["revision"]+1})
        self.assertEqual(V3Service(self.root).read(first["id"]), updated)

    def test_new_database_only_creates_v3_tables(self):
        session = self.service.save(ident(self.step(self.service.new())))
        with self.service.history.connection() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("v3_sessions", tables)
        self.assertTrue(tables.isdisjoint({"conversations", "turns", "attachments"}))
        self.assertEqual(V3Service(self.root).read(session["id"]), session)

    def test_preview_budget_authorization_and_expiry(self):
        now = [1.]
        s = V3Service(self.root, clock=lambda: now[0])
        session = s.new()
        data = fixture(session)
        with self.assertRaises(ValueError):
            s.preview({**data,"scope":{"web":True}})
        with patch("storage.v3.MAX_SESSION_BYTES", 5), self.assertRaises(HistoryError):
            s.preview(data)
        preview = s.preview(data)
        with self.assertRaises(ValueError):
            s.start({**ident(session), "consent":False, "preview_id":preview["preview_id"]})
        with self.assertRaises(HistoryError):
            send(s, preview)
        preview = s.preview(data)
        with patch("storage.v3.skill_version",return_value="changed"), self.assertRaises(HistoryError):
            send(s, preview)
        preview = s.preview(data)
        s.set_key("synthetic")
        with self.assertRaises(HistoryError):
            send(s, preview)
        now[0] += SESSION_TTL+1
        s.reap()
        with self.assertRaises(HistoryError):
            s.read(session["id"])
        self.assertFalse(s.history.path.exists())

    def test_both_providers_only_after_consent_and_same_recipient_for_review(self):
        for name,adapter in (("paratera",paratera),("deepseek",deepseek)):
            response1 = response("本期权益继续有效。〔E1〕")
            response2 = response({"decision":"approve","outcome":"answered"})
            if name == "paratera":
                response1["choices"][0]["message"]["tool_calls"] = []
            with patch("model_api.ModelClient.request",side_effect=[response1,response2]) as request:
                s = V3Service(self.root, provider=name, key="fixture-token")
                data = fixture(s.new())
                preview = s.preview({**data,"demo":False})
                self.assertFalse(request.called)
                result = send(s,preview)
                self.assertNotIn("fixture-token",str(result)+str(preview))
                self.assertIn("权益",result["turns"][-1]["result"]["answer"])
                self.assertEqual(request.call_count,2)
                for call in request.call_args_list:
                    self.assertEqual(call.args[0],preview["recipient"])
                    self.assertEqual(call.args[0],adapter.BASE_URL+"/chat/completions")
                    self.assertEqual(call.args[1]["model"],adapter.MODEL)
                    self.assertNotIn("fixture-token",str(call))
                with self.assertRaises(HistoryError):
                    send(s,preview)
                self.assertEqual(request.call_count,2)

    def test_late_model_return_after_deletion_or_task_switch(self):
        for delete in (True,False):
            entered,release = Event(),Event()
            def delayed(*args,**kwargs):
                entered.set()
                release.wait(5)
                return response("删除后不应保留。〔E2〕")
            with patch("model_api.ModelClient.request",side_effect=delayed) as request:
                service = V3Service(self.root,key="fixture-token")
                saved = service.save(ident(send(service,service.preview(fixture(service.new())))))
                p = service.preview({**fixture(saved),"demo":False})
                j = service.start({**ident(saved),"consent":True,"preview_id":p["preview_id"]})
                try:
                    self.assertTrue(entered.wait(2))
                    if delete:
                        service.end(ident(saved),delete=True)
                    else:
                        changed = service.select_task(ident(saved))
                finally:
                    release.set()
                until = monotonic()+3
                while service.jobs.active and monotonic()<until:
                    sleep(.005)
                self.assertEqual(request.call_count,1)
                with self.assertRaises(HistoryError):
                    service.jobs.read(j["job_id"])
                if delete:
                    self.assertFalse(service.list()["conversations"])
                else:
                    self.assertEqual(V3Service(self.root).read(saved["id"]),changed)

    def test_http_task_endpoints(self):
        service = self.service
        with LocalServer(service,0) as server:
            thread = Thread(target=server.serve_forever,daemon=True)
            thread.start()
            client = HTTPConnection("127.0.0.1",server.server_port,timeout=4)
            def api(path,body=None):
                client.request("GET" if body is None else "POST","/api/"+path,
                               None if body is None else json.dumps(body),{"Content-Type":"application/json"})
                r = client.getresponse()
                self.assertEqual(r.status,200)
                return json.loads(r.read())
            try:
                session=api("new",{})
                changed=api("task/select",{**ident(session),"title":"第二项"})
                sid,tid=changed["id"],changed["active_task"]
                self.assertEqual(api("tasks?session="+sid)["active_task"],tid)
                self.assertEqual(api(f"memory?session={sid}&task={tid}")["task"]["title"],"第二项")
            finally:
                client.close()
                server.shutdown()
                thread.join(timeout=2)

    def test_v3_can_run_without_any_legacy_calculator_import(self):
        script = """
import sys
from tests.test_v3_service import *
with TemporaryDirectory() as d:
    s = V3Service(Path(d),demo_only=True)
    first = send(s,s.preview(fixture(s.new())))
    second = send(s,s.preview(fixture(first,1)))
    assert '183' in second['turns'][-1]['result']['answer']
    assert not {'agent.runtime_r2','agent.runtime_r3','agent.billing','agent.billing_r2',
                'agent.actions_r2','agent.plan_inputs','calculator'} & set(sys.modules)
"""
        run([sys.executable,"-B","-c",script],cwd=ROOT,check=True,timeout=12)
