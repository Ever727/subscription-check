"""Public trial daily limits and opt-in feedback. Reports are local CLI only."""
import argparse
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from threading import Lock, local
from unicodedata import normalize

from conversations import HistoryError, conversation_id


SCHEMA = """
CREATE TABLE IF NOT EXISTS daily (
    day TEXT, visitor BLOB, hosted INTEGER, personal INTEGER, PRIMARY KEY(day,visitor)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS networks (
    day TEXT, bucket BLOB, starts INTEGER, PRIMARY KEY(day,bucket)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS feedback (
    ref BLOB UNIQUE, day TEXT, visitor BLOB, solved INTEGER, source TEXT, comment TEXT
);
CREATE INDEX IF NOT EXISTS by_day ON feedback(day);
"""
SOURCES = ("unknown", "friend", "invite", "search", "other")
# A last check for obvious contact details and credentials, not automatic anonymization.
SENSITIVE = re.compile(
    r"@|https?://|www\.|(?:\d[\s.,()\-+]*){6}|(?:\d{1,3}\.){3}\d{1,3}|"
    r"(?<![a-z0-9])(?:sk|ghp|github_pat|xox[baprs])[-_]|bearer\s+|api[\s_-]*key|"
    r"[a-z0-9_+/=-]{24}|姓名|我叫|微信号|手机号|身份证|订单号|"
    r"(?:密码|口令|账号|帐号|密钥|电话|住址|微信|token|password|secret|qq)\s*(?:是|[:=]|[a-z0-9_-]{4,})",
    re.I)


def today():
    return datetime.now(timezone(timedelta(hours=8))).date()


def _digest(*values):
    # Inputs for visitor/network are already pseudonymous. Rotate the reporting
    # identifiers by day and keep network counters separate from visitor counts.
    return sha256("\0".join(values).encode()).digest()


def _report(db, day, comments):
    visitors, hosted, personal = db.execute(
        "SELECT count(*),coalesce(sum(hosted),0),coalesce(sum(personal),0) FROM daily WHERE day=?",
        (day,)).fetchone()
    sources, notes = {}, []
    count = solved = 0
    for visitor, answer, source, comment in db.execute(
            "SELECT visitor,solved,source,comment FROM feedback WHERE day=? ORDER BY rowid", (day,)):
        count += 1
        solved += answer
        # One attribution per responding visitor, using the latest explicit source.
        if visitor not in sources or source != "unknown":
            sources[visitor] = source
        if comments and comment:
            notes.append(comment)
    result = {
        "date": day, "timezone": "UTC+08:00", "visitors": visitors,
        "starts": hosted + personal, "hosted": hosted, "personal": personal,
        "feedback": count, "solved": solved, "solved_rate": solved / count if count else None,
        "respondents": len(sources),
        "sources": {s: sum(value == s for value in sources.values()) for s in SOURCES},
    }
    if comments:
        result["comments"] = notes
    return result


class Usage:
    def __init__(self, path=":memory:", *, hosted_daily=5, site_daily=100, personal_daily=20,
                 ip_daily=30, retention_days=30):
        if (any(type(v) is not int or v < 0 for v in (hosted_daily, site_daily, personal_daily, ip_daily))
                or type(retention_days) is not int or not 1 <= retention_days <= 365):
            raise ValueError("请检查每日额度和保留天数。")
        self.hosted, self.site, self.personal, self.ip = hosted_daily, site_daily, personal_daily, ip_daily
        self.retention = timedelta(days=retention_days - 1)
        self.last_cleanup = None
        self.lock, self.pending = Lock(), local()
        if str(path) != ":memory:":
            path = Path(path)
            path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
            path.touch(mode=0o600, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.executescript(SCHEMA)
        self.cleanup()

    def close(self):
        with self.lock:
            self.db.close()

    def cleanup(self):
        """May also be called by the visitor reaper during idle periods."""
        with self.lock:
            self._day()

    def _day(self):
        # Compute the day while holding the same lock as the counter update.
        day = today()
        if self.last_cleanup != day:
            cutoff = (day - self.retention).isoformat()
            with self.db:
                self.db.execute("DELETE FROM networks WHERE day < ?", (day.isoformat(),))
                self.db.execute("DELETE FROM daily WHERE day < ?", (cutoff,))
                self.db.execute("DELETE FROM feedback WHERE day < ?", (cutoff,))
            self.last_cleanup = day
        return day.isoformat()

    def _keys(self, visitor, ip):
        day = self._day()
        return day, _digest(day, "visitor", visitor), _digest(day, "network", ip)

    def _left(self, day, person, network):
        hosted, personal = self.db.execute(
            "SELECT hosted,personal FROM daily WHERE day=? AND visitor=?", (day, person)).fetchone() or (0, 0)
        total = self.db.execute("SELECT coalesce(sum(hosted),0) FROM daily WHERE day=?", (day,)).fetchone()[0]
        used = self.db.execute("SELECT starts FROM networks WHERE day=? AND bucket=?", (day, network)).fetchone()
        network_left = self.ip - (used[0] if used else 0)
        return {"hosted_left": max(0, min(network_left, self.hosted - hosted, self.site - total)),
                "personal_left": max(0, min(network_left, self.personal - personal))}

    def quota(self, visitor, ip):
        with self.lock:
            return self._left(*self._keys(visitor, ip))

    def reserve(self, visitor, ip, mode):
        self.pending.last = None
        if mode not in ("hosted", "personal"):
            raise HistoryError(400, "请先选择模型。")
        with self.lock, self.db:
            keys = self._keys(visitor, ip)
            day, person, network = keys
            self.db.execute("BEGIN IMMEDIATE")
            if not self._left(*keys)[mode + "_left"]:
                raise HistoryError(429, "当前模型或网络的今日试用额度已用完，请明天再试。")
            self.db.execute("""INSERT INTO daily VALUES (?,?,?,?) ON CONFLICT(day,visitor) DO UPDATE SET
                hosted=hosted+excluded.hosted, personal=personal+excluded.personal""",
                (day, person, mode == "hosted", mode == "personal"))
            self.db.execute("""INSERT INTO networks VALUES (?,?,1)
                ON CONFLICT(day,bucket) DO UPDATE SET starts=starts+1""", (day, network))
            left = self._left(*keys)
        self.pending.last = (visitor, ip, mode, keys)
        return left

    def refund(self, visitor, ip, mode):
        """Undo only the calling thread's most recent reservation if startup failed."""
        last = getattr(self.pending, "last", None)
        if last and last[:3] == (visitor, ip, mode):
            day, person, network = last[3]
            with self.lock, self.db:
                self.db.execute("UPDATE daily SET hosted=hosted-?, personal=personal-? WHERE day=? AND visitor=?",
                                (mode == "hosted", mode == "personal", day, person))
                self.db.execute("DELETE FROM daily WHERE day=? AND visitor=? AND hosted+personal=0", (day, person))
                self.db.execute("UPDATE networks SET starts=starts-1 WHERE day=? AND bucket=?", (day, network))
                self.db.execute("DELETE FROM networks WHERE day=? AND bucket=? AND starts=0", (day, network))
            self.pending.last = None

    def feedback(self, visitor, data):
        """Explicit submissions only. Caller checks turn existence and ownership."""
        if not isinstance(data, dict) or data.keys() - {"id", "turn", "solved", "source", "comment"}:
            raise HistoryError(400, "请检查反馈字段。")
        sid = conversation_id(data.get("id"))
        turn, solved = data.get("turn"), data.get("solved")
        source, comment = data.get("source", "unknown"), data.get("comment", "")
        if (type(turn) is not int or not 1 <= turn < 2**31 or type(solved) is not bool or source not in SOURCES
                or not isinstance(comment, str) or len(comment) > 300):
            raise HistoryError(400, "请检查反馈选项，意见最多 300 字。")
        comment = " ".join(comment.split())
        if not comment.isprintable() or SENSITIVE.search(normalize("NFKC", comment)):
            raise HistoryError(400, "请去除联系方式、账号、订单、密钥等个人信息后再提交。")
        ref = _digest("feedback", visitor, sid, str(turn))
        with self.lock, self.db:
            day = self._day()
            self.db.execute("INSERT OR REPLACE INTO feedback VALUES (?,?,?,?,?,?)",
                            (ref, day, _digest(day, "visitor", visitor), solved, source, comment))
        return {"ok": True}

    def report(self, day=None, *, comments=False):
        with self.lock:
            current = self._day()
            return _report(self.db, day or current, comments)


def main():
    parser = argparse.ArgumentParser(description="查看公开试用每日统计。日期按北京时间计算。")
    parser.add_argument("--db", type=Path, required=True, help="试用统计 SQLite 文件")
    parser.add_argument("--date", type=date.fromisoformat, default=today(), help="YYYY-MM-DD，默认今天")
    parser.add_argument("--comments", action="store_true", help="同时查看自愿填写的意见，分享前请再次脱敏")
    args = parser.parse_args()
    try:
        with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            print(json.dumps(_report(db, args.date.isoformat(), args.comments), ensure_ascii=False, indent=2))
    except sqlite3.Error:
        parser.error("无法读取统计，请检查文件路径与读权限。")


if __name__ == "__main__":
    main()
