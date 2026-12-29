"""Offline audit of published synthetic samples. Does not grade natural language or use a model."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from tests.acceptance import decisions, journeys

EVIDENCE = Path(__file__).resolve().parents[2] / "docs" / "acceptance"
SUITES = {"original": decisions.CASES, "extended": decisions.EXTENDED, "fresh": decisions.FRESH}
CODES = {1: "dde6612", 2: "5fe737b", 3: "822a34c"}
SCHEDULE = {(n, s) for n in (1, 2, 3) for s in ("original", "extended")} | {(3, "fresh")}


def records(name):
    path = EVIDENCE / (name + "-observations.jsonl")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def require(value, label):
    if not value:
        raise ValueError(label)


def audit(text, flows):
    cases = {name: {a[0] for a in json.loads(path.read_bytes())} for name, path in SUITES.items()}
    digests = {name: sha256(path.read_bytes()).hexdigest() for name, path in SUITES.items()}
    questions = {f"{k}-{n}": turn["message"] for k, steps in journeys.TASKS.items()
                 for n, turn in enumerate(steps, 1)}
    files = {k: sha256(path.read_bytes()).hexdigest() for k, path in journeys.FILES.items()}
    seen = defaultdict(set)
    results = defaultdict(Counter)
    versions = defaultdict(set)
    for data, is_flow in ((text, False), (flows, True)):
        for row in data:
            n, case = row["round"], row["case"]
            group = "journey" if is_flow else row["suite"]
            key = (n, group)
            require(key in (SCHEDULE | {(2, "journey"), (3, "journey")}), "unexpected batch")
            require(case not in seen[key], "duplicate observation")
            seen[key].add(case)
            require(row["model"] == decisions.MODEL and row["commit"] == CODES[n], "different system")
            versions[n].add(row["skill_version"])
            require(type(row["passed"]) is bool and (row["passed"] is (row["reason"] is None)),
                    "missing or inconsistent grade")
            if not row["passed"]:
                require(isinstance(row["reason"], str) and row["reason"].strip(), "empty failure note")
            else:
                require(row["answer"].strip() and row["sources"] and not row["outcome"]
                        and row["review"]["decision"] == "approve", "unavailable passed")
                require(all(f"〔{label}〕" in row["answer"] for label in row["sources"]), "unlinked label")
            require(row["calls"] > 0 and row["tokens"] > 0 and row["seconds"] > 0, "unknown usage")
            if is_flow:
                require(case in questions and row["check"] == journeys.EXPECTED[case] and
                        row["question"] == questions[case] and row["files"] == files, "changed fixture")
                if case.split("-")[0] in journeys.WEB:
                    require(row["fixture_approvals"] and set(row["fixture_pages"]) <=
                            {journeys.PAGE, journeys.TERMS} and row["fixture_pages"], "web fixture missing")
                    require(any(c.startswith("W") for c in row["sources"]), "expected page")
                    if case == "linked-1":
                        require(row["fixture_pages"] == [journeys.PAGE, journeys.TERMS], "linked page")
                    if case == "search-1":
                        require(row["fixture_searches"] and "research" in row["fixture_approvals"], "search")
                else:
                    require(not any(row["web"].values()) and not row["fixture_pages"], "unexpected page")
            else:
                require(row["cases_sha256"] == digests[group] and not any(row["web"].values()), "wrong suite")
                if row["passed"]:
                    require(row["status"] == "complete" and "E1" in row["sources"], "missing material")
            results[key].update(total=1, passed=int(row["passed"]), calls=row["calls"], tokens=row["tokens"])
    for n, name in SCHEDULE:
        require(seen[n, name] == cases[name], "incomplete case coverage")
    for n in (2, 3):
        require(seen[n, "journey"] == questions.keys(), "incomplete journey coverage")
    require(all(len(s) == 1 for s in versions.values()) and len(set.union(*versions.values())) == 3,
            "uncontrolled skill version")
    return results


def main():
    stats = audit(records("coverage"), records("journey"))
    for n in CODES:
        for suite in [*SUITES, "journey"]:
            if (n, suite) in stats:
                r = stats[n, suite]
                print(n, CODES[n], suite, f"{r['passed']}/{r['total']}", r["calls"], "calls", r["tokens"], "tokens")


if __name__ == "__main__":
    main()
