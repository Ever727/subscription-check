"""Load a named, fixed set of local instructions once per turn."""
from hashlib import sha256
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2] / "skills" / "v3"
BASE = ("task_understanding", "evidence_analysis", "response_composition")
OPTIONAL = ("cost_analysis", "subscription_exit", "web_research")
REVIEW = ("response_review", "evidence_analysis", "memory_management")
NAMES = tuple(dict.fromkeys(BASE + OPTIONAL + REVIEW))


def load_skills():
    return {name: (ROOT / name / "SKILL.md").read_text(encoding="utf-8") for name in NAMES}


def skill_version(skills=None):
    texts = load_skills() if skills is None else skills
    return sha256("\0".join(k + "\0" + texts[k] for k in NAMES).encode()).hexdigest()


def instructions(skills, phase, web):
    if phase in ("review", "recheck"):
        policy = "\n\n".join(skills[k] for k in REVIEW)
        if phase == "recheck":
            policy += """

只核验本轮修订后的 candidate 全文。先根据原问和原件独立检查，再对照 previous_candidate、previous_issues 和 change。
上轮意见也可能有错。检查改动有没有丢掉问题、条件、例外或引入新承诺。已知答案和真实缺口都说清即可批准。
本次是最后一次核验。实质问题仍在就返回 revise，整稿不发布。不得代写、选取段落或改用旧稿。"""
        return policy
    names = BASE + (("web_research",) if web else ())
    policy = {
        "agent": "材料足够时直接写答复。必要时调用可用工具，之后根据结果调整。",
        "draft": "工具调查已结束。只根据可见依据直接作答，缺资料时说明缺项。",
        "repair": ("对照原问和原件逐项核对 candidate 和 issues，审查建议也可能有错。修正判断本身，"
                   "围绕原问重写完整短答，保留其他已答的要点。先改首句和表格中的错误保证，不靠文末声明补救。"
                   "有争议的费用写明触发条件和适用时的金额，缺依据就指出不确定的部分。不要为了简短删掉关键分支。"
                   "去掉无依据的附加推测，不另加假设。证据不足时仍回答能确认的部分。"
                   "用 calculation_layout 中对象的 input 还原 {{calc:...}}。每稿独立，先定义再引用，勿抄结果。"
                   "对照 cited_sources 和原件，分别标明用户选择和适用条款，纠正限制范围。"
                   "直接输出完整答复，按独立结论用空行分段，各段带必要限定和引用。"),
    }[phase]
    return "\n\n".join([*(skills[k] for k in names), policy])
