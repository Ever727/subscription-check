"""Opt-in R3. Keep R2's tool permissions and budget, delegate semantic review."""

from pathlib import Path
from secrets import token_hex

from . import review_r3
from .actions_r2 import R2Tools, skill_r2
from .review_v25 import require
from .runtime_r2 import R2Turn
from .state import R3
from .tools import Invalid


def skill_r3(name):
    # The material, subscription and research instructions are shared with R2.
    if name not in ("task_understanding", "response_composition", "evidence_review", "cost_analysis", "revision"):
        return skill_r2(name).split("\n", 1)[1]
    text = (Path(__file__).resolve().parents[1] / "skills" / R3 / name / "SKILL.md").read_text("utf-8")
    if not text.startswith(f"# {R3} / {name}\n"):
        raise Invalid("skill_version")
    return text


def _canonical(ref, fragments):
    # Only a redundant exact quote may be dropped. No fuzzy matching, rebinding
    # to another occurrence, or trusting a different location from the model.
    if (isinstance(ref, dict) and set(ref) == {"id", "quote"}
            and ref["id"] in fragments and fragments[ref["id"]]["quote"] == ref["quote"]):
        return {"id": ref["id"]}
    return ref


class R3Tools(R2Tools):
    skill_loader = staticmethod(skill_r3)

    def refresh(self):
        super().refresh()
        # A question follows the same review path whether or not there is an answer.
        del self.specs["ask_user"]
        self.specs["submit_answer"] = (
            "按问题分组提交待审原句与追问。只有追问时也用此工具，直接写 gaps 的 text。"
            "计算工具只返回缺项数据，请自行提出需要用户补充的具体问题。金额解释用 uses 选择计算行。",
            self.specs["submit_answer"][1])

    def cite(self, ref, path, target=None):
        return super().cite(_canonical(ref, self.ledger.refs), path, target)


class R3Turn(R2Turn):
    contract = R3
    tools_class = R3Tools
    skill_loader = staticmethod(skill_r3)
    instructions = "\n".join(skill_r3(k) for k in ("subscription_exit", "cost_analysis"))
    repair_instruction = skill_r3("revision")

    def _table(self, plan):
        rows, descriptor = super()._table(plan)
        descriptor.update(gaps=plan["gaps"], missing_ranges=plan.get("missing_ranges", []))
        return rows, descriptor

    def review_fields(self, *, estimate):
        if estimate:
            return {"batch": "0000000000"}
        self.batch = token_hex(5)
        return {"batch": self.batch}

    def publish(self, **data):
        batch, self.batch = self.batch, None
        self.feedback = {}
        actions = self.tools.task
        fresh = not (self.task["questions"] or actions.changes or actions.withdrawals)
        return review_r3.publish(batch=batch, feedback=self.feedback, fresh=fresh, **data)

    def repair_fields(self, permit):
        key = permit.get("gap_id") or permit.get("claim_id") or permit["targets"][0]
        if permit.get("anchors"):
            key = tuple((a["id"], a["quote"]) for a in permit["anchors"])
        return {"feedback": self.feedback.get(key, {})}

    def repair_input(self, response, frozen):
        require(isinstance(response, dict))
        if "ref" in response:
            response["ref"] = _canonical(response["ref"], frozen["refs"])
        if "refs" in response.get("claim", {}):
            claim = response["claim"]
            require(isinstance(claim["refs"], list))
            claim["refs"] = [_canonical(r, frozen["refs"]) for r in claim["refs"]]
        return response


def run_turn(**inputs):
    return R3Turn(**inputs).run()
