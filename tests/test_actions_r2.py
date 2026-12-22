"""R2 model-facing contracts and frozen input permissions. All transports are fixtures."""
from copy import deepcopy
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent.actions_r2 import PLAN, SUBMIT, R2Tools, SKILLS, skill_r2
from agent.budget import Budget
from agent.demo import reply
from agent.state import R2
from agent.task_evidence import TaskLedger
from agent.tools import decode, skill, validate
from conversations import HistoryError
from storage.service import Service
from tests.acceptance import fixtures_r2
from tests.acceptance.scenarios import FakeClock, ScriptedTransport
from tests.test_authorization_v25 import text_file
from tests.test_service_v2 import session_data, start_data, wait_for


def parameters(raw):
    return decode(raw["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])


def duration():
    return parameters(fixtures_r2.draft("cost", 1, 1))


def make_tools():
    task = {"task_id": "one", "number": 1, "user_source_id": "u", "questions": [], "facts": []}
    case = fixtures_r2.cases()["cost"][0]
    ledger = TaskLedger(task, case["message"], [dict(source_id="m", version=1, kind="text",
                         label="原件", content=case["material"])], [], "normal")
    ledger.payload({})
    return R2Tools(ledger, task, {"web": False}, lambda: None, lambda _: False,
                   Budget(clock=FakeClock()), None, lambda *args: None)


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.tools = make_tools()

    def prepare(self, args):
        self.tools.task.begin()
        name, data = self.tools.prepare("calculate_plan", deepcopy(args))
        self.tools.preflight(name, data)
        return data

    def test_registration_and_calculation_commit_together(self):
        plan = duration()
        prepared = self.prepare(plan)
        self.assertFalse(self.tools.task.questions)
        self.assertFalse(self.tools.task.changes)
        self.tools.task.accept()
        summary = self.tools.execute("calculate_plan", prepared)
        self.assertEqual(summary["question"], "Q1")
        self.assertEqual(summary["rows"][0]["amount"], "48")
        self.assertEqual(self.tools.task.changes[0]["new"]["value"], "连续使用八个月")
        self.assertEqual(self.tools.task.changes[0]["new"]["question_id"],
                         self.tools.task.questions[0]["question_id"])

    def test_published_protocol_examples_match_live_schemas(self):
        path = Path(__file__).resolve().parents[1] / "docs" / "agent-v2.5-protocol.md"
        section = path.read_text(encoding="utf-8").split("## R2\n", 1)[1].split("\n## ", 1)[0]
        examples = [json.loads(s) for s in re.findall(r"`{3}json\n(.*?)\n`{3}", section, re.S)]
        self.assertGreaterEqual(len(examples), 8)
        for args, schema in zip(examples, (PLAN, SUBMIT, PLAN, SUBMIT, SUBMIT)):
            validate(args, schema)
        for i, turn in ((0, 1), (2, 2)):
            reference = parameters(fixtures_r2.draft("cost", turn, 1))
            for key in ("charges", "horizon", "goal", "currency"):
                self.assertEqual(examples[i][key], reference[key])
        prepared = self.prepare(examples[0])
        self.tools.task.accept()
        summary = self.tools.execute("calculate_plan", prepared)
        self.assertEqual(summary["rows"][0]["amount"], "48")

    def test_rejected_and_duplicate_attempts_leave_no_durable_id(self):
        for extra in ({"question": {"id": "Q8"}}, {"question": {"id": "算钱"}},
                      {"question": {"intent": "问", "anchors": [{"id": "E2", "quote": "每月 16 元"}]}},
                      {"horizon": {"id": "E2", "quote": "前 3 个月"}}, {"horizon": {"id": "F1"}},
                      {"horizon": {"id": "E1", "quote": "连续使用四个月"}}, {"total": "48"}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.prepare({**duration(), **extra})
            self.assertFalse(self.tools.task.questions)
            self.assertFalse(self.tools.task.changes)
        self.prepare(duration())
        self.assertEqual(self.tools.task.proposed[0]["id"], "Q1")

    def test_horizon_is_mandatory_even_if_unique(self):
        plan = duration()
        del plan["horizon"]
        with self.assertRaises(ValueError) as ctx:
            self.prepare(plan)
        self.assertEqual(ctx.exception.code, "missing_binding")

    def test_fragment_ids_reject_overrides_and_unread_ranges(self):
        r = self.tools.ledger.bind({"id": "E2", "quote": "每月 16 元"})
        self.assertEqual(self.tools.cite({"id": r}, "refs")["quote"], "每月 16 元")
        with self.assertRaises(ValueError):
            self.tools.cite({"id": r, "quote": "每月 16 元"}, "refs")
        self.tools.ledger.records["E2"]["read_ranges"] = [[0, 2]]
        with self.assertRaises(ValueError) as ctx:
            self.tools.cite({"id": "E2", "quote": "每月 16 元"}, "refs")
        self.assertEqual(ctx.exception.code, "unread_source")

    def test_seven_separate_skill_versions_and_contract_examples(self):
        definitions = {x["function"]["name"]: x["function"]["parameters"] for x in self.tools.definitions()}
        self.assertFalse({"request_search", "read_webpage", "search_web"} & definitions.keys())
        for name in SKILLS:
            r2 = skill_r2(name)
            self.assertNotEqual(r2, skill(name))
            self.assertIn(R2, r2)
            for line in r2.splitlines():
                if line.startswith("{") and name != "evidence_review":
                    tool = {"cost_analysis": "calculate_plan", "task_understanding": "ask_user",
                            "response_composition": "submit_answer"}[name]
                    validate(json.loads(line), definitions[tool])
        with self.assertRaises(ValueError):
            skill_r2("../cost_analysis")

    def test_only_reserved_draft_can_submit_direct_table(self):
        data = json.dumps({**duration(), "output": "fees_only"})
        with self.assertRaises(ValueError):
            self.tools.direct(data)
        self.assertIsNone(self.tools.plan)
        self.assertEqual(self.tools.direct(data, closing=True)["plan_id"], "P1")


class R2Service(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.clock = FakeClock()
        self.wire = ScriptedTransport()
        self.service = self.open(R2)
        self.session = self.service.new()

    def open(self, version):
        return Service(self.folder, clock=self.clock, v25=version, client_factory=self.wire.client_factory)

    def preview(self, message, material=None, history=(), **kw):
        return self.service.preview({**session_data(self.session), "message": message,
                                     "history_selection": list(history),
                                     "attachments": [text_file(material)] if material else [], **kw})

    def send(self, p, *steps):
        self.wire.steps = iter(steps)
        job = self.service.start(start_data(p))
        self.session = wait_for(self.service.jobs, job["job_id"])["result"]
        return self.session["turns"][-1]["result"]

    def price_first(self, confirm=True):
        case = fixtures_r2.cases()["cost"][0]
        p = self.preview(case["message"], case["material"])
        result = self.send(p, fixtures_r2.draft("cost", 1, 1), fixtures_r2.draft("cost", 1, 2),
                           reply({"goals": [{"id": "Q1", "status": "partial"}],
                                  "decisions": [{"id": k, "verdict": "SUPPORTED"} for k in ("C1","C2","C3","G1")],
                                  "issues": [], "confirmed_changes": [1] if confirm else [],
                                  "fee_checks": [{"plan_id": "P1", "items": [
                                      {"line": "C1", "ref": "R2", "scope_refs": ["R3"]}],
                                      "excluded": [], "unresolved": []}]}))
        return result

    def test_history_and_new_task_have_disjoint_authorizations(self):
        self.assertIn("48", self.price_first()["answer"])
        self.assertEqual(self.preview("补充", history=[1])["facts"][0]["id"], "F1")
        self.assertEqual(self.preview("补充")["facts"], [])
        self.assertEqual(self.preview("新任务", mode="switch")["facts"], [])
        self.assertFalse(self.service.history.path.exists())

    def test_awaiting_choice_persists_after_restart_and_does_not_reactivate_eight(self):
        self.price_first()
        quote = "四个月或八个月还没决定"
        p = self.preview(quote, history=[1])
        result = self.send(p, reply(tool="ask_user", args={"question": {"id": "Q1"}, "field": "duration",
            "fact_changes": [{"op": "suspend", "fact": "F1", "refs": [{"id":"E1","quote":quote}]}]}))
        self.assertEqual(result["status"], "needs_input")
        self.assertNotIn("48", result["answer"])
        self.session = self.service.save(session_data(self.session))
        self.service = self.open(R2)
        self.session = self.service.read(self.session["id"])
        p = self.preview("再看看", history=[1])
        self.assertFalse(p["facts"])
        self.assertNotIn("连续使用八个月", str(p))
        self.assertIn("每月 16 元", str(p))
        self.assertEqual(len(p["questions"]), 1, "暂停时长不应删除用户问题")

    def test_unapproved_choice_and_stale_plan_not_published(self):
        result = self.price_first(False)
        self.assertFalse(result["claims"])
        self.assertFalse(self.preview("继续", history=[1])["facts"])

    def test_versions_are_readable_but_cannot_cross_resume(self):
        self.price_first()
        self.session = self.service.save(session_data(self.session))
        for v in (True, False):
            legacy = self.open(v)
            session = legacy.read(self.session["id"])
            self.assertTrue(session["legacy"])
            self.assertIn("48", session["turns"][0]["result"]["answer"])
            with self.assertRaises(HistoryError):
                legacy.preview({**session_data(session), "message":"继续"})
        self.assertEqual(self.open(R2).read(self.session["id"])["contract_version"], R2)

    def test_protocol_rejection_can_be_repaired_before_review(self):
        bad = {**duration(), "question": {"id": "核对费用"}}
        case = fixtures_r2.cases()["cost"][0]
        p = self.preview(case["message"], case["material"])
        result = self.send(p, reply(tool="calculate_plan", args=bad),
                           reply(tool="calculate_plan", args=duration(), number=2),
                           fixtures_r2.draft("cost", 1, 2), TimeoutError())
        feedback = json.loads(next(m["content"] for m in self.wire.sent[1]["messages"] if m["role"] == "tool"))
        self.assertEqual(feedback["code"], "invalid_target")
        self.assertIn("denied_invalid_target", result["diagnostics"])
        packet = json.loads(self.wire.sent[-1]["messages"][-1]["content"])
        self.assertEqual(len(packet["questions"]), 1)
        self.assertEqual(packet["claims"][0]["calculation"]["value"], "48")
        self.assertFalse(result["claims"])

    def test_web_is_unavailable_and_preview_cannot_be_reused(self):
        with self.assertRaises(ValueError):
            self.preview("联网", scope={"web": True})
        p = self.preview("继续")
        with self.assertRaises(ValueError):
            self.service.start(start_data(p, consent=False))
        self.assertFalse(self.wire.sent)

    def test_missing_fact_repair_uses_approved_view_without_automatic_selection(self):
        self.price_first()
        case = fixtures_r2.cases()["cost"][1]
        p = self.preview(case["message"], case["material"], [1])
        omitted = parameters(fixtures_r2.draft("cost", 2, 1))
        del omitted["horizon"]
        self.send(p, reply(tool="calculate_plan", args=omitted), TimeoutError())
        feedback = json.loads(next(m["content"] for m in self.wire.sent[-1]["messages"] if m["role"] == "tool"))
        self.assertEqual(feedback["next"], "revise_args")
        self.assertEqual(feedback["path"], "horizon")
        self.assertEqual(feedback["candidates"][0]["id"], "F1")
        self.assertNotIn("plan_id", feedback)

    def _replacement(self):
        p = self.preview("改为四个月", fixtures_r2.cases()["cost"][1]["material"], history=[1])
        args = parameters(fixtures_r2.draft("cost", 2, 1))
        args["horizon"] = {"id": "E1", "quote": "四个月"}
        args["fact_changes"] = [{"op":"replace", "fact":"F1", "subject":"用户", "role":"choice",
                                 "attribute":"期间", "value":"四个月", "refs":[args["horizon"]]}]
        return p, reply(tool="calculate_plan", args=args), reply({"answers":[
            {"question":{"id":"Q1"}, "plan_id":"P1", "claims":[{"text":"四个月收费75元。","uses":["P1.K3"]}]}]})

    def test_replacement_not_restored_on_timeout(self):
        self.price_first()
        result = self.send(*self._replacement(), TimeoutError())
        self.assertEqual(result["diagnostics"][-1], "transport_error")
        self.assertEqual(result["state"]["task_delta"]["fact_changes"][0]["op"], "suspend")
        p = self.preview("继续",history=[1,2])
        self.assertFalse(p["facts"])
        self.assertNotIn("连续使用八个月", str(p))

    def test_add_cannot_disguise_a_replacement_by_renaming_duration(self):
        self.price_first()
        p, request, _ = self._replacement()
        args = parameters(request)
        change, = args["fact_changes"]
        change.pop("fact")
        change.update(op="add", attribute="使用期限")
        self.send(p, reply(tool="calculate_plan", args=args), TimeoutError())
        feedback = json.loads(next(m["content"] for m in self.wire.sent[-1]["messages"] if m["role"] == "tool"))
        self.assertEqual(feedback["code"], "explicit_replace_required")
        self.assertNotIn("plan_id", feedback)

    def test_unrelated_duration_does_not_erase_the_reviewable_rights_source(self):
        p = self.preview("关闭后还能预约吗？", "本期预约有效。")
        self.send(p, reply({"answers": [{
            "question": {"intent": "权益", "anchors": [{"id": "E1", "quote": "关闭后还能预约吗"}]},
            "claims": [{"text": "本期可以继续预约。", "refs": [{"id": "E2", "quote": "本期预约有效"}]}]}]}),
            reply({"decisions": [{"id": "C1", "verdict": "SUPPORTED"}],
                   "goals": [{"id": "Q1", "status": "complete"}], "issues": []}))
        case = fixtures_r2.cases()["cost"][0]
        p = self.preview(case["message"], case["material"], history=[1])
        self.send(p, fixtures_r2.draft("cost", 1, 1),
                  reply({"answers": [{"question": {"id": "Q2"}, "plan_id": "P1"}]}), TimeoutError())
        packet = json.loads(self.wire.sent[-1]["messages"][-1]["content"])
        retained = [c["text"] for c in packet["claims"] if c["targets"] == ["Q1"]]
        self.assertEqual(retained, ["本期预约有效"])

    def test_replacement_is_committed_only_after_review(self):
        self.price_first()
        result = self.send(*self._replacement(), reply({
            "goals":[{"id":"Q1","status":"complete"}], "confirmed_changes":[1], "issues":[],
            "decisions":[{"id":f"C{n}","verdict":"SUPPORTED"} for n in range(1,5)],
            "fee_checks":[{"plan_id":"P1","items":[
                {"line":"C1","ref":"R3","scope_refs":["R6"]},
                {"line":"C2","ref":"R5","scope_refs":["R7"]}],"excluded":[],"unresolved":[]}]}))
        packet = json.loads(self.wire.sent[-1]["messages"][-1]["content"])
        self.assertEqual(packet["claims"][2]["calculation"]["value"],"75")
        self.assertIn("四个月收费75元",result["answer"], packet["plans"])
        current = self.preview("再算",history=[1,2])
        self.assertEqual([f["value"] for f in current["facts"]], ["四个月"])
        self.assertNotIn("八个月",str(current))
        old = self.preview("再算",history=[1])
        self.assertNotIn("八个月",str(old))
        self.assertNotIn("四个月",str(old))
        self.assertEqual(old["facts"],[])

    def test_invalid_excerpt_only_blocks_its_own_statement(self):
        p = self.preview("预约和相册呢？", "本期预约有效。")
        result = self.send(p, reply({"answers":[{
            "question":{"intent":"核对权限","anchors":[{"id":"E1","quote":"预约和相册呢"}]},
            "claims":[{"text":"本期内预约有效。","refs":[{"id":"E2","quote":"本期预约有效"}]},
                      {"text":"相册永久保留。","refs":[{"id":"F99"}]}]}]}),
            reply({"decisions":[{"id":"C1","verdict":"SUPPORTED"}],
                   "goals":[{"id":"Q1","status":"partial"}],"issues":[]}))
        self.assertIn("本期内预约有效",result["answer"])
        self.assertNotIn("永久",result["answer"])
        self.assertIn("stale_reference",result["diagnostics"])

    def test_table_cannot_be_bypassed_by_an_unbound_explanation(self):
        args = duration()
        case = fixtures_r2.cases()["cost"][0]
        p = self.preview(case["message"], case["material"])
        result = self.send(p, reply(tool="calculate_plan",args=args),
                           reply({"answers":[{"question":{"id":"Q1"},"plan_id":"P1",
                             "claims":[{"text":"全部收费999元","refs":[{"id":"E2","quote":"每月 16 元"}]}]}]}),
                           reply({"goals":[{"id":"Q1","status":"partial"}],
                                  "decisions":[{"id":k,"verdict":"SUPPORTED"} for k in ("C1","C2","G1")],
                                  "confirmed_changes":[1], "issues":[]}), TimeoutError())
        self.assertNotIn("999",result["answer"])
        self.assertIn("48",result["answer"])
        self.assertNotIn("999",self.wire.sent[-2]["messages"][-1]["content"])
