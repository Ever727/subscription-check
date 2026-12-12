"""Build an allowlisted trial ZIP; never package private histories or credentials."""

import argparse
from hashlib import sha256
from pathlib import Path
import zipfile


ROOT = Path(__file__).resolve().parents[1]
PROGRAMS = ("agent.py", "analysis_jobs.py", "answer_writer.py", "calculation_tool.py", "app.py", "chat_agent.py",
            "conversation_context.py", "cost_plan.py", "cost_duration.py", "conversations.py", "duration.py",
            "evidence_scope.py", "exit_task.py", "launch.py", "materials.py", "model_api.py", "model_profiles.py",
            "sessions.py", "subscription.py", "task_types.py", "web_evidence.py", "web_selection.py", "web_research.py", "web_scope.py", "web_tools.py")


def build(output):
    files = [ROOT / name for name in PROGRAMS]
    files += [ROOT / "web" / name for name in ("app.js", "index.html", "styles.css", "privacy.js", "models.js", "examples.json")]
    files += [ROOT / name for name in ("启动订阅有数.command", "启动订阅有数.bat", "start.sh",
                                      "docs/quickstart.md", "tests/mock_app.py")]
    files = sorted(files)
    for path in files:
        if path.is_symlink() or not path.is_file():
            raise ValueError("打包清单必须是存在的普通文件。")
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            relative = path.relative_to(ROOT)
            archive.write(path, "subscription-check/" + relative.as_posix())
        archive.writestr("subscription-check/README.md", (ROOT / "docs/quickstart.md").read_text(encoding="utf-8"))
    digest = sha256(output.read_bytes()).hexdigest()
    output.with_suffix(".sha256").write_text(digest + "  " + output.name + "\n")
    return output, len(files) + 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "myworkspace/releases/subscription-check-trial.zip")
    args = parser.parse_args()
    output, count = build(args.output)
    print(f"已打包 {count} 个公开程序文件：{output}")


if __name__ == "__main__":
    main()
