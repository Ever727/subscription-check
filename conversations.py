"""Persist conversations, evidence, and the submitted attachments."""

import json
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import PurePath

from materials import FILE_TYPES


ID_PATTERN = r"[0-9a-f]{32}"
TURN_PATTERN = r"[1-9][0-9]{0,15}"
CONVERSATION_CHANGED = "这段对话已有更新，请查看最新回复后再发送。"

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    updated_at INTEGER NOT NULL,
    last_turn INTEGER NOT NULL,
    context TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS turns (
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    number INTEGER NOT NULL,
    message TEXT NOT NULL,
    model_label TEXT NOT NULL,
    answer TEXT NOT NULL,
    pending_estimate TEXT,
    PRIMARY KEY (conversation_id, number)
);
CREATE TABLE IF NOT EXISTS attachments (
    conversation_id TEXT NOT NULL,
    turn INTEGER NOT NULL,
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    content BLOB NOT NULL,
    PRIMARY KEY (conversation_id, turn, position),
    FOREIGN KEY (conversation_id, turn) REFERENCES turns(conversation_id, number)
);
"""


class HistoryError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def conversation_id(value):
    if not isinstance(value, str) or not re.fullmatch(ID_PATTERN, value):
        raise ValueError("无法识别这段对话，请从历史会话中重新打开。")
    return value


def turn_number(value, minimum=1):
    if type(value) is not int or not minimum <= value < 2**53:
        raise ValueError("无法识别这条消息，请刷新后重试。")
    return value


def attachment_info(identifier, turn, position, name):
    suffix = PurePath(name).suffix.lower()
    return {
        "name": name, "suffix": suffix, "kind": FILE_TYPES[suffix][0],
        "url": f"/api/conversations/{identifier}/{turn}/{position}",
    }


class ConversationStore:
    def __init__(self, path):
        self.path = path

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path.touch(mode=0o600, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            yield db

    def list(self):
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                "SELECT id, title FROM conversations ORDER BY updated_at DESC, id"
            )]

    def read(self, identifier):
        with self.connection() as db:
            db.execute("BEGIN")
            turns = [{
                "number": row["number"], "message": row["message"], "model_label": row["model_label"],
                "answer": json.loads(row["answer"]), "attachments": [],
            } for row in db.execute(
                "SELECT number, message, model_label, answer FROM turns "
                "WHERE conversation_id = ? ORDER BY number", (identifier,),
            )]
            if not turns:
                raise HistoryError(404, "这段对话没有已保存的消息。")
            for row in db.execute(
                "SELECT turn, position, name FROM attachments WHERE conversation_id = ? ORDER BY turn, position",
                (identifier,),
            ):
                turns[row["turn"] - 1]["attachments"].append(
                    attachment_info(identifier, row["turn"], row["position"], row["name"])
                )
            return {"turns": turns}

    def context(self, identifier, after_turn):
        with self.connection() as db:
            row = db.execute("SELECT last_turn, context FROM conversations WHERE id = ?", (identifier,)).fetchone()
        if after_turn != (row["last_turn"] if row else 0):
            raise HistoryError(409, CONVERSATION_CHANGED)
        return json.loads(row["context"]) if row else {}

    def append(self, identifier, turn, model_label):
        number = turn.answer["turn"]
        updated = time.time_ns()
        context = json.dumps(turn.context)
        with self.connection() as db:
            if number == 1:
                title = " ".join(turn.message.split())
                if not title:
                    first_attachment, _ = turn.attachments[0]
                    title = first_attachment.label
                title = title if len(title) <= 64 else title[:63] + "…"
                written = db.execute(
                    "INSERT INTO conversations(id, title, updated_at, last_turn, context) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
                    (identifier, title, updated, number, context),
                )
            else:
                written = db.execute(
                    "UPDATE conversations SET updated_at = ?, last_turn = ?, context = ? WHERE id = ? AND last_turn = ?",
                    (updated, number, context, identifier, number - 1),
                )
            if written.rowcount != 1:
                raise HistoryError(409, CONVERSATION_CHANGED)
            db.execute(
                "INSERT INTO turns(conversation_id, number, message, model_label, answer, pending_estimate) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (identifier, number, turn.message, model_label, json.dumps(turn.answer),
                 json.dumps(turn.pending_estimate) if turn.pending_estimate is not None else None),
            )
            db.executemany(
                "INSERT INTO attachments(conversation_id, turn, position, name, content) VALUES (?, ?, ?, ?, ?)",
                ((identifier, number, index, material.label, raw)
                 for index, (material, raw) in enumerate(turn.attachments, 1)),
            )
        return {
            "number": number, "message": turn.message, "model_label": model_label, "answer": turn.answer,
            "attachments": [
                attachment_info(identifier, number, index, material.label)
                for index, (material, _) in enumerate(turn.attachments, 1)
            ],
        }

    def attachment(self, identifier, turn, position):
        with self.connection() as db:
            row = db.execute(
                "SELECT name, content FROM attachments WHERE conversation_id = ? AND turn = ? AND position = ?",
                (identifier, turn, position),
            ).fetchone()
        if row is None:
            raise HistoryError(404, "找不到这个附件。")
        return row["name"], FILE_TYPES[PurePath(row["name"]).suffix.lower()][1], row["content"]

    def snapshot(self, identifier):
        """A transactional snapshot for the memory/session boundary."""
        with self.connection() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT context, last_turn FROM conversations WHERE id = ?", (identifier,)).fetchone()
            if row is None:
                raise HistoryError(404, "会话不存在或临时会话已清除，请新建会话。")
            context = json.loads(row["context"])
            turns = []
            for item in db.execute("SELECT * FROM turns WHERE conversation_id = ? ORDER BY number", (identifier,)):
                turns.append({"number": item["number"], "message": item["message"], "model_label": item["model_label"],
                              "answer": json.loads(item["answer"]), "pending_estimate": json.loads(item["pending_estimate"]) if item["pending_estimate"] else None,
                              "files": []})
            for item in db.execute("SELECT turn, name, content FROM attachments WHERE conversation_id = ? ORDER BY turn, position", (identifier,)):
                turns[item["turn"] - 1]["files"].append((item["name"], item["content"]))
            return {"context": context, "turns": turns, "revision": context.get("_revision", row["last_turn"])}

    def revision(self, identifier):
        with self.connection() as db:
            row = db.execute("SELECT context, last_turn FROM conversations WHERE id = ?", (identifier,)).fetchone()
        if row is None:
            return None
        return json.loads(row["context"]).get("_revision", row["last_turn"])

    def write_snapshot(self, identifier, snapshot, expected_revision=None):
        """Persist the complete snapshot after checking its stored revision."""
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT context, last_turn FROM conversations WHERE id = ?", (identifier,)).fetchone()
            actual = json.loads(row["context"]).get("_revision", row["last_turn"]) if row else None
            if actual != expected_revision:
                raise HistoryError(409, CONVERSATION_CHANGED)
            if row:
                db.execute("DELETE FROM attachments WHERE conversation_id = ?", (identifier,))
                db.execute("DELETE FROM turns WHERE conversation_id = ?", (identifier,))
                db.execute("DELETE FROM conversations WHERE id = ?", (identifier,))
            first = snapshot["turns"][0]
            title = " ".join(first["message"].split()) or first["files"][0][0]
            context = {**snapshot["context"], "_revision": snapshot["revision"]}
            db.execute("INSERT INTO conversations VALUES (?, ?, ?, ?, ?)",
                       (identifier, title[:64], time.time_ns(), len(snapshot["turns"]), json.dumps(context)))
            for item in snapshot["turns"]:
                db.execute("INSERT INTO turns VALUES (?, ?, ?, ?, ?, ?)",
                           (identifier, item["number"], item["message"], item["model_label"], json.dumps(item["answer"]),
                            json.dumps(item["pending_estimate"]) if item["pending_estimate"] is not None else None))
                db.executemany("INSERT INTO attachments VALUES (?, ?, ?, ?, ?)",
                               ((identifier, item["number"], position, name, raw)
                                for position, (name, raw) in enumerate(item["files"], 1)))

    def delete(self, identifier):
        with self.connection() as db:
            db.execute("DELETE FROM attachments WHERE conversation_id = ?", (identifier,))
            db.execute("DELETE FROM turns WHERE conversation_id = ?", (identifier,))
            db.execute("DELETE FROM conversations WHERE id = ?", (identifier,))
