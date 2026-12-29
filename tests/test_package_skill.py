import subprocess
import sys
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PackageSkillTests(unittest.TestCase):
    def test_bundle_builds_and_validates(self):
        r = subprocess.run(
            [sys.executable, "scripts/package_skill.py"],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        zpath = ROOT / "dist" / "forgemind-skill.zip"
        self.assertTrue(zpath.exists())
        with zipfile.ZipFile(zpath) as z:
            names = z.namelist()
            self.assertIn("SKILL.md", names)
            self.assertIn("scripts/run_forgemind.py", names)
            for n in names:
                text = z.read(n).decode("utf-8")
                self.assertNotIn("https://", text, n)
                self.assertNotIn("__pycache__", n)

    def test_listing_draft_within_limits(self):
        text = (ROOT / "docs" / "agensi-listing.md").read_text(encoding="utf-8")
        self.assertIn("ForgeMind multi-agent task review", text)
        self.assertLessEqual(len("ForgeMind multi-agent task review"), 60)


if __name__ == "__main__":
    unittest.main()
