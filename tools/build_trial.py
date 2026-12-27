"""Build the local-only trial from a manifest. Never copy user data or model profiles."""
import argparse
from hashlib import sha256
from pathlib import Path
import zipfile


ROOT = Path(__file__).resolve().parents[1]
PROGRAMS = """
app.py analysis_jobs.py conversations.py launch.py materials.py model_api.py
model_manager.py model_profiles.py previews.py web_scope.py web_tools.py
agent/__init__.py agent/auto_web.py agent/budget.py agent/permissions.py
agent/v3/__init__.py agent/v3/arithmetic.py agent/v3/calculations.py agent/v3/demo.py
agent/v3/language.py agent/v3/memory.py agent/v3/notes.py agent/v3/runtime.py agent/v3/skills.py
agent/v3/sources.py agent/v3/tools.py
providers/__init__.py providers/custom.py providers/deepseek.py providers/paratera.py
storage/__init__.py storage/history.py storage/local.py storage/v3.py storage/v3_store.py
web/app.js web/documents.js web/examples.json web/guest.js web/index.html web/mark.svg
web/models.css web/models.js web/privacy.css web/privacy.js web/receipt.svg web/styles.css
web/trial.css web/turns.js web/ui.js web/v3.js
启动订阅有数.command 启动订阅有数.bat start.sh docs/quickstart.md
""".split()
SKILLS = ("cost_analysis", "evidence_analysis", "memory_management", "response_composition",
          "response_review", "subscription_exit", "task_understanding", "web_research")
PDF = "node_modules/pdfjs-dist"


def manifest():
    paths = PROGRAMS + [f"skills/v3/{skill}/SKILL.md" for skill in SKILLS]
    for name in paths:
        yield ROOT, name, name
    # pnpm links the dependency to its package store. Package only runtime assets
    # and licenses, and do not follow any links inside the resolved package.
    vendor = (ROOT / PDF).resolve()
    if not (vendor / "legacy/build/pdf.mjs").is_file():
        raise ValueError("请先在仓库根目录执行 pnpm install --frozen-lockfile。")
    for name in ("LICENSE", "legacy/build/pdf.mjs", "legacy/build/pdf.worker.mjs"):
        yield vendor, name, PDF + "/" + name
    for folder in ("cmaps", "standard_fonts", "wasm"):
        for path in sorted((vendor / folder).iterdir()):
            if path.name.startswith("LICENSE") or path.suffix in {".ttf", ".pfb", ".bcmap", ".wasm"} \
                    or path.name == "openjpeg_nowasm_fallback.js":
                name = path.relative_to(vendor).as_posix()
                yield vendor, name, PDF + "/" + name


def build(output):
    files = list(manifest())
    for base, name, _ in files:
        path = base / name
        if path.resolve() != path or not path.is_file():
            raise ValueError("打包清单必须是存在的普通文件。")
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for base, name, target in files:
            archive.write(base / name, "subscription-check/" + target)
        archive.writestr("subscription-check/README.md", (ROOT / "docs/quickstart.md").read_bytes())
    digest = sha256(output.read_bytes()).hexdigest()
    output.with_suffix(".sha256").write_text(digest + "  " + output.name + "\n")
    return output, len(files) + 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "myworkspace/releases/subscription-check-trial.zip")
    args = parser.parse_args()
    output, count = build(args.output)
    print(f"已打包 {count} 个公开程序文件，保存至 {output}")


if __name__ == "__main__":
    main()
