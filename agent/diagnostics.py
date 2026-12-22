"""A small, value-free projection for normal turns. The optional sink is test-only."""
from time import monotonic

from .state import CONTRACT as TASK_CONTRACT, R2, R3
from .tools import LABELS

VERSION = 1
CONTRACT = "v2.4"
# Activity logs and per-question traces have different replay semantics.
TASK_TRACE_VERSION = 2


def trace_version(contract):
    if contract == R3:
        return 4
    if contract == R2:
        return 3
    if contract == TASK_CONTRACT:
        return TASK_TRACE_VERSION
    if contract in ("v2.1", "v2.2", "v2.3", CONTRACT):
        return VERSION
    return None


NORMAL_STOPS = {"extension_refused", "approval_refused", "approval_timeout", "approval_unavailable",
                "recipient_denied", "limit", "budget_exhausted", "batch_skipped", "transport_failed",
                "no_candidates", "empty_document", "duplicate_action", "repeated_action", "repeated_query",
                "repeated_link"}


class Journal:
    def __init__(self, budget, ledger, sink=None):
        self.budget, self.ledger, self.sink = budget, ledger, sink
        self.start, self.seq, self.batch = monotonic(), 0, 0
        self.sent = self.received = 0
        self.active = {}
        self.counts = {}
        self.tools = {}
        self.evidence_added = 0
        self.access = None

    def select(self, index, name):
        self.active = {"ordinal": index, "call_ref": f"b{self.batch}.{index}",
                       "tool": name if name in LABELS else "unknown"} if index is not None else {}

    def emit(self, stage, *, status="ok", code=None, **fields):
        # Only code-owned stage names and counts enter the ordinary result.
        self.seq += 1
        self.sent += stage == "send"
        self.received += stage == "receive"
        self.counts[stage] = self.counts.get(stage, 0) + 1
        if stage == "evidence":
            self.evidence_added += self.ledger.version - fields["ledger_before"]
        if stage == "finish":
            tool = self.active["tool"]
            stats = self.tools.setdefault(tool, {"attempts": 0, "first": status, "errors": 0})
            stats["attempts"] += 1
            stats["last"] = status
            if status == "blocked" and code not in NORMAL_STOPS:
                stats["errors"] += 1
            if stats["errors"] and status == "ok":
                stats["subsequent_success"] = True
        if self.sink is None:
            return
        counts = self.access.counts
        details = dict(schema_version=VERSION, contract_version=CONTRACT,
                       event_seq=self.seq, turn=self.ledger.turn, step=self.budget.calls,
                       batch=self.batch, stage=stage, status=status, code=code,
                       model_calls=self.budget.calls, tokens_reported=self.budget.total_tokens,
                       usage_known=not self.budget.report()["usage_missing"],
                       search=counts["search"], read=counts["read"], http_reserved=counts["http"],
                       http_sent=self.sent, http_received=self.received,
                       ledger_after=self.ledger.version,
                       elapsed_ms=int(1000 * (monotonic() - self.start)), **self.active)
        self.sink.event({**details, **fields})

    def summary(self):
        return {"version": VERSION, "contract": CONTRACT, "stages": dict(self.counts),
                "tools": self.tools, "evidence_added": self.evidence_added,
                "http_sent": self.sent, "http_received": self.received}
