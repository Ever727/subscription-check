"""Task identity, source locations and invalidation independent of any model."""
from copy import deepcopy
import unittest

from agent.evidence import EvidenceError
from agent.state import affected_by, apply_changes, empty, project
from agent.task_evidence import TaskLedger


def loc(source, quote, start=0):
    return {"source_id": source, "version": 1, "turn_id": 1, "offset": start, "quote": quote}


def fact(key, source, quote, role="choice", field="期间"):
    return {"fact_id": key, "subject": "本人", "scope": "task", "attribute": field,
            "value": quote, "validity": "active", "refs": [loc(source, quote)], "role": role}


def apply(state, *edits, **extras):
    return apply_changes(state, {"revision": state["revision"]+1, "task_id": "task",
                                 "fact_changes": edits, **extras}, state["revision"])


def add(row):
    return {"op": "add", "new": row}


class TaskStateTests(unittest.TestCase):
    def test_replacement_invalidates_only_actual_consumers_with_equal_values(self):
        old = apply(empty("task"), add(fact("price", "A", "25元")), add(fact("once", "B", "25元")),
                    nodes=[{"id": k, "depends_on": v, "task_id": "task"} for k, v in
                           [("months", ["price"]), ("total", ["months", "once"]), ("text", ["total"])]])
        snapshot = deepcopy(old)
        new = apply(old, {"op": "replace", "fact": "price", "new": fact("new", "C", "30元")})
        self.assertEqual(snapshot, old)
        self.assertEqual({k for k,v in new["nodes"].items() if v.get("stale")},
                         {"price", "months", "total", "text"})
        self.assertEqual(project(new, {("A", 1): {"content": "25元"}})["facts"], [])
        self.assertEqual(project(new, {("C", 1): {"content": "30元"}})["facts"][0]["value"], "30元")

    def test_conflict_is_not_last_upload_wins_and_policy_is_independent(self):
        old = apply(empty("task"), add(fact("policy", "T", "仍需付款", "policy", "付款")),
                    add(fact("old", "A", "开启", "observation", "续订")))
        change = {"op": "replace", "fact": "old", "new": fact("new", "B", "关闭", "observation", "续订")}
        conflict = apply(old, change)
        self.assertEqual([conflict["facts"][k]["validity"] for k in ("old", "new")], ["disputed"]*2)
        later = apply(old, {**change, "confirmed_later": True})
        self.assertEqual([later["facts"][k]["validity"] for k in ("policy", "old", "new")],
                         ["active", "superseded", "active"])
        with self.assertRaises(EvidenceError):
            apply(old, {**change, "fact": "policy", "confirmed_later": True})

    def test_cycle_missing_parent_wrong_scope_and_revision_fail_closed(self):
        for nodes in ({"x": {"depends_on": ["y"]}},
                      {"x": {"depends_on": ["y"]}, "y": {"depends_on": ["x"]}}):
            with self.assertRaises(EvidenceError):
                affected_by(nodes, [])
        with self.assertRaises(EvidenceError):
            apply(empty("task"), nodes=[{"id": "x", "task_id": "other"}])
        with self.assertRaises(EvidenceError):
            apply(empty("task"), revision=2)
        with self.assertRaises(EvidenceError):
            apply(empty("task"), task_id="other")

    def test_hanging_choice_is_not_an_authorized_active_fact(self):
        chosen = apply(empty("task"), add(fact("h", "U", "八个月")))
        paused = apply(chosen, {"op": "suspend", "fact": "h"})
        view = {("U", 1): {"content": "八个月"}}
        self.assertEqual(len(project(chosen, view)["facts"]), 1)
        self.assertEqual(project(paused, view)["facts"], [])

    def test_duplicate_text_must_be_disambiguated_and_old_contract_still_locatable(self):
        task = {"number": 4, "user_source_id": "new"}
        material = {"label": "材料", "kind": "text", "source_id": "doc", "version": 1,
                    "content": "甲同价，乙同价"}
        history = [{"number": 1, "user_source_id": "prev", "message": "先看合同", "mode": "normal",
                    "materials": [{"label": "材料", "kind": "image", "source_id": "photo", "version": 1,
                                   "content": "data:image/png;base64,AA==", "page": 8}]}]
        ledger = TaskLedger(task, "已操作", [material], history, "after")
        cite = {"id": "E2", "quote": "同价"}
        with self.assertRaises(EvidenceError) as raised:
            ledger.citation(cite)
        self.assertEqual([p["offset"] for p in raised.exception.errors], [1, 5])
        bound = ledger.bind({**cite, "offset": 5})
        self.assertEqual(ledger.citation(bound)["offset"], 5)
        for bad in ({"offset": 3}, {"offset": True}, {"version": 2}, {"source_id": "photo"}):
            with self.assertRaises(EvidenceError):
                ledger.citation({**cite, **bad})
        photo = ledger.citation({"id": "E4", "quote": "到期前可用", "region": "第二段"})
        self.assertEqual((photo["source_id"], photo["turn_id"], photo["page"]), ("photo", 1, 8))
        self.assertNotIn("prior_observation", photo)
