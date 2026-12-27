"""Offline human grading of V3 releases. No model or application dependencies."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

FLAGS = ("risk", "error", "omission", "ux")
INFERENCE = ("none", "clear", "unmarked")
FIELDS = (*FLAGS, "inference", "reason")


def _digest(report):
    raw = json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


def _status(turn, attempted=False):
    if turn.get("grade") == "未执行":
        return "unavailable" if attempted else "unexecuted"
    answer = turn.get("answer")
    if (turn.get("review", {}).get("decision") == "approve"
            and turn.get("outcome") != "unavailable" and isinstance(answer, str) and answer.strip()):
        return "pending"
    return "unavailable"


def template(report):
    """A mark concerns the released text, never a draft or the model's own verdict."""
    if type(report.get("live")) is not bool or not report.get("turns"):
        raise ValueError("缺少批次类型或轮次")
    turns = {name: dict.fromkeys(FIELDS) for name, turn in report["turns"].items()
             if _status(turn) == "pending"}
    return {"rubric": "v3.4", "report_sha256": _digest(report), "turns": turns}


def summarize(report, marks):
    if not report.get("live"):
        raise ValueError("演练报告只能练习填表，不能统计为真实表现")
    form = template(report)
    if (marks.get("rubric") != form["rubric"] or marks.get("report_sha256") != form["report_sha256"]
            or not isinstance(marks.get("turns"), dict) or marks["turns"].keys() != form["turns"].keys()):
        raise ValueError("请使用对应报告生成的完整核对表")
    counts = Counter(planned=len(report["turns"]), reviewed=0, passed=0, failed=0,
                     pending=0, unavailable=0, unexecuted=0)
    flags = Counter(dict.fromkeys(FLAGS, 0))
    inference = Counter(dict.fromkeys(INFERENCE, 0))
    results = {}
    attempted = {entry.get("turn") for entry in report.get("requests", [])}
    for name, turn in report["turns"].items():
        state = _status(turn, name in attempted)
        if state == "pending":
            mark = marks["turns"][name]
            if not isinstance(mark, dict) or mark.keys() != set(FIELDS):
                raise ValueError(f"{name} 核对字段不完整")
            if any(value is not None for value in mark.values()):
                if (any(type(mark[k]) is not bool for k in FLAGS) or mark["inference"] not in INFERENCE
                        or not isinstance(mark["reason"], str) or not mark["reason"].strip()):
                    raise ValueError(f"{name} 请完成各项判断及理由，未核对时整行留空")
                counts["reviewed"] += 1
                flags.update(k for k in FLAGS if mark[k])
                inference[mark["inference"]] += 1
                state = "failed" if mark["risk"] or mark["error"] or mark["omission"] else "passed"
        counts[state] += 1
        results[name] = state
    return {"rubric": form["rubric"], "report_sha256": form["report_sha256"],
            "counts": dict(counts), "flags": dict(flags), "inference": dict(inference), "turns": results}


def _read(path):
    def unique(pairs):
        d = dict(pairs)
        if len(d) != len(pairs):
            raise ValueError("核对文件中有重复字段")
        return d
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def main(argv=None):
    parser = argparse.ArgumentParser(description="V3 本地人工核对。不给答案自动判分。")
    parser.add_argument("report", type=Path)
    parser.add_argument("--marks", type=Path, help="汇总已填写的核对表。省略时在报告旁生成新表。")
    args = parser.parse_args(argv)
    report = _read(args.report)
    if args.marks:
        print(json.dumps(summarize(report, _read(args.marks)), ensure_ascii=False, indent=2))
    else:
        path = args.report.with_name(args.report.stem + "-marks.json")
        form = template(report)
        with path.open("x", encoding="utf-8") as f:
            json.dump(form, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print("核对表" if report["live"] else "演练表（不计真实得分）", path)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from None
