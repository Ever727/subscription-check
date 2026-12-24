"""Shared SQLite connection, session identifiers and history errors."""

import re
import sqlite3
from contextlib import closing, contextmanager


ID_PATTERN = r"[0-9a-f]{32}"
CONVERSATION_CHANGED = "这段对话已有更新，请查看最新回复后再发送。"


class HistoryError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def conversation_id(value):
    if not isinstance(value, str) or not re.fullmatch(ID_PATTERN, value):
        raise ValueError("无法识别这段对话，请从历史会话中重新打开。")
    return value


class ConversationStore:
    def __init__(self, path):
        self.path = path

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path.touch(mode=0o600, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode = WAL")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            yield db
