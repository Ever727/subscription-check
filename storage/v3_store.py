"""Append immutable V3 turns. Keep current task projections separate from the V2 snapshot tables."""
from base64 import b64decode, b64encode
import json
import sqlite3
import time

from agent.v3 import notes
from conversations import ConversationStore, HistoryError, CONVERSATION_CHANGED
from storage import history


SCHEMA = """
CREATE TABLE IF NOT EXISTS v3_sessions (
    id TEXT PRIMARY KEY, revision INTEGER NOT NULL, storage_version INTEGER NOT NULL,
    title TEXT NOT NULL, updated_at INTEGER NOT NULL, active_task TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS v3_tasks (
    session TEXT NOT NULL REFERENCES v3_sessions(id) ON DELETE CASCADE,
    id TEXT NOT NULL, state TEXT NOT NULL, PRIMARY KEY(session, id)
);
CREATE TABLE IF NOT EXISTS v3_turns (
    session TEXT NOT NULL, number INTEGER NOT NULL, task TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(session, number),
    FOREIGN KEY(session, task) REFERENCES v3_tasks(session, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS v3_task_history ON v3_turns(session, task, number);
CREATE TABLE IF NOT EXISTS v3_sources (
    session TEXT NOT NULL, turn INTEGER NOT NULL, position INTEGER NOT NULL,
    meta TEXT NOT NULL, content BLOB NOT NULL, PRIMARY KEY(session, turn, position),
    FOREIGN KEY(session, turn) REFERENCES v3_turns(session, number) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS v3_events (
    session TEXT NOT NULL REFERENCES v3_sessions(id) ON DELETE CASCADE,
    position INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(session, position)
);
"""
PNG = "data:image/png;base64,"


def _encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _append(db, sid, turn):
    # Only one copy of the bytes. Keep local material labels separate from model aliases.
    sources = turn["sources"]
    material_refs = []
    by_id = {s["id"]: i for i, s in enumerate(sources)}
    for item in turn["materials"]:
        index = by_id[item["id"]]
        material_refs.append([index, {k: v for k, v in item.items() if k != "content"}])
    row = {k: v for k, v in turn.items() if k not in ("materials", "sources")}
    row["materials"] = material_refs
    db.execute("INSERT INTO v3_turns VALUES (?,?,?,?)",
               (sid, turn["number"], turn["task_id"], _encode(row)))
    for pos, source in enumerate(sources):
        meta = {k: v for k, v in source.items() if k != "content"}
        text = source["content"]
        if source["kind"] == "image":
            if not text.startswith(PNG):
                raise ValueError("图片保存格式无效。")
            raw = b64decode(text[len(PNG):], validate=True)
        else:
            raw = text.encode("utf-8")
        db.execute("INSERT INTO v3_sources VALUES (?,?,?,?,?)", (sid, turn["number"], pos, _encode(meta), raw))


def _write_task(db, sid, task):
    db.execute("""INSERT INTO v3_tasks VALUES (?,?,?)
               ON CONFLICT(session,id) DO UPDATE SET state=excluded.state""",
               (sid, task["id"], _encode(task)))


def _save_projection(db, old, session, task):
    """Only new, optional model notes can fail independently of an approved turn."""
    tid = task["id"]
    prior = old["tasks"].get(tid)
    last = session["turns"][-1]
    if (not old["saved"] or len(old["turns"]) == len(session["turns"])
            or last["task_id"] != tid or last["result"]["memory_status"] != "updated"):
        _write_task(db, session["id"], task)
        return
    db.execute("SAVEPOINT projection")
    try:
        _write_task(db, session["id"], task)
    except sqlite3.Error:
        if not db.in_transaction:
            raise
        db.execute("ROLLBACK TO projection")
        notes.rollback(task, prior, last)
        _write_task(db, session["id"], task)
    db.execute("RELEASE projection")


class V3Store(ConversationStore):
    def initialize(self):
        super().initialize()
        with self.connection() as db:
            db.executescript(SCHEMA)

    def list(self):
        with self.connection() as db:
            sessions = "SELECT id,title,updated_at FROM v3_sessions"
            if history.exists(db):
                sessions += " UNION ALL SELECT id,title,updated_at FROM conversations"
            return [dict(row) for row in db.execute(
                f"SELECT id,title FROM ({sessions}) ORDER BY updated_at DESC,id")]

    def revision(self, identifier):
        with self.connection() as db:
            row = db.execute("SELECT revision FROM v3_sessions WHERE id=?", (identifier,)).fetchone()
            return row[0] if row else history.revision(db, identifier)

    def write(self, old, session):
        sid = session["id"]
        saved = old["saved"]
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT revision, storage_version FROM v3_sessions WHERE id=?", (sid,)).fetchone()
            if saved:
                if not row or row["storage_version"] != 1 or row["revision"] != old["revision"]:
                    raise HistoryError(409, CONVERSATION_CHANGED)
                db.execute("UPDATE v3_sessions SET revision=?, updated_at=?, active_task=? WHERE id=?",
                           (session["revision"], time.time_ns(), session["active_task"], sid))
            else:
                if row or history.revision(db, sid) is not None:
                    raise HistoryError(409, CONVERSATION_CHANGED)
                title = " ".join(session["turns"][0]["message"].split())[:64] or "附件分析"
                db.execute("INSERT INTO v3_sessions VALUES (?,?,?,?,?,?)",
                           (sid, session["revision"], 1, title, time.time_ns(), session["active_task"]))
            for tid, task in session["tasks"].items():
                if not saved or old["tasks"].get(tid) != task:
                    _save_projection(db, old, session, task)
            start = len(old["turns"]) if saved else 0
            for turn in session["turns"][start:]:
                _append(db, sid, turn)
            for i, event in enumerate(session.get("events", ())):
                before = old.get("events", ())
                if not saved or i >= len(before) or before[i] != event:
                    db.execute("""INSERT INTO v3_events VALUES (?,?,?)
                               ON CONFLICT(session,position) DO UPDATE SET data=excluded.data""", (sid, i, _encode(event)))

    def read_session(self, identifier):
        with self.connection() as db:
            db.execute("BEGIN")
            header = db.execute("SELECT * FROM v3_sessions WHERE id=?", (identifier,)).fetchone()
            if header is None:
                return history.restore(db, identifier)
            if header["storage_version"] != 1:
                raise HistoryError(409, "此会话的存储版本暂不支持。")
            tasks = {r["id"]: json.loads(r["state"]) for r in db.execute(
                "SELECT id,state FROM v3_tasks WHERE session=? ORDER BY rowid", (identifier,))}
            turns = [json.loads(r[0]) for r in db.execute(
                "SELECT payload FROM v3_turns WHERE session=? ORDER BY number", (identifier,))]
            for turn in turns:
                turn["sources"] = []
            for row in db.execute("SELECT * FROM v3_sources WHERE session=? ORDER BY turn, position", (identifier,)):
                meta, raw = json.loads(row["meta"]), row["content"]
                meta["content"] = PNG + b64encode(raw).decode("ascii") if meta["kind"] == "image" else raw.decode("utf-8")
                turns[row["turn"] - 1]["sources"].append(meta)
            for turn in turns:
                turn["materials"] = [{**meta, "content": turn["sources"][idx]["content"]}
                                     for idx, meta in turn["materials"]]
            events = [json.loads(row[0]) for row in db.execute(
                "SELECT data FROM v3_events WHERE session=? ORDER BY position", (identifier,))]
        return dict(id=identifier, revision=header["revision"], contract_version="v3", saved=True, legacy=False,
                    turns=turns, tasks=tasks, active_task=header["active_task"], events=events)

    def delete(self, identifier, *, expected_revision=None):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT revision FROM v3_sessions WHERE id=?", (identifier,)).fetchone()
            if row:
                if row["revision"] != expected_revision:
                    raise HistoryError(409, CONVERSATION_CHANGED)
                db.execute("DELETE FROM v3_sessions WHERE id=?", (identifier,))
            else:
                history.delete(db, identifier, expected_revision)
