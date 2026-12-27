"""A local ZIP must be usable in a clean directory and contain no organizer data."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from agent.v3.skills import NAMES
from tools.build_trial import build, PDF, PROGRAMS, ROOT, SKILLS


class TrialBundleTests(unittest.TestCase):
    def test_manifest_includes_all_skills_and_only_public_app_files(self):
        self.assertCountEqual(SKILLS, NAMES)
        for name in PROGRAMS:
            self.assertTrue((ROOT / name).is_file(), name)
            self.assertNotIn(Path(name).parts[0], {"private-data", "myworkspace", "tests", "trial_server.py"})
        self.assertIn("web/guest.js", PROGRAMS)
        self.assertIn("web/models.js", PROGRAMS)

    @unittest.skipUnless((ROOT / PDF / "legacy/build/pdf.mjs").is_file(), "pnpm dependencies not installed")
    def test_extracted_zip_can_run_without_checkout_or_node(self):
        with TemporaryDirectory() as path:
            archive, count = build(Path(path) / "trial.zip")
            with ZipFile(archive) as z:
                self.assertEqual(len(set(z.namelist())), count)
                for name in z.namelist():
                    self.assertTrue(name.startswith("subscription-check/"))
                    self.assertFalse({"private-data", "myworkspace", ".env", ".git", "tests",
                                      "model-profiles.json", "trial_server.py"}.intersection(Path(name).parts))
                z.extractall(path)
            result = subprocess.run([sys.executable, "-B", "-E", "-s", "-c", """
from pathlib import Path
from app import V3Service, _asset
s = V3Service(Path("private-data"), demo_only=True)
assert s.config()["autosave"] and s.config()["skill_version"]
assert not s.config()["allow_web"]
assert s.new()["contract_version"] == "v3"
for url in ("/", "/app.js", "/models.js", "/guest.js", "/examples.json",
            "/vendor/pdfjs/legacy/build/pdf.mjs", "/vendor/pdfjs/legacy/build/pdf.worker.mjs"):
    assert _asset(url)[1]
"""], cwd=Path(path) / "subscription-check", capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
