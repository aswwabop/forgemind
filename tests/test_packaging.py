import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import forgemind


ROOT = Path(__file__).resolve().parents[1]


class PackagingTests(unittest.TestCase):
    @unittest.skipIf(sys.version_info < (3, 11), "tomllib requires Python 3.11")
    def test_project_metadata(self):
        import tomllib

        project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
        self.assertEqual(project["name"], "forgemind")
        self.assertEqual(project["version"], forgemind.__version__)
        self.assertEqual(project["requires-python"], ">=3.10")
        self.assertTrue((ROOT / project["readme"]).is_file())
        self.assertEqual(project.get("dependencies", []), [])
        self.assertEqual(project["scripts"]["forgemind"], "forgemind.cli:main")

    def test_console_rejects_missing_demo_db_without_creating_it(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(subprocess.CalledProcessError) as error:
                self.run_cli(directory, "serve", "--db", "missing.db")
            self.assertEqual(error.exception.returncode, 2)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_help_and_version_leave_working_directory_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            for args, expected in [
                (["--help"], "usage: forgemind"),
                (["serve", "--help"], "usage: forgemind serve"),
                (["--version"], f"forgemind {forgemind.__version__}"),
            ]:
                with self.subTest(args=args):
                    self.assertIn(expected, self.run_cli(directory, *args))
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_documented_demo_is_ephemeral(self):
        with tempfile.TemporaryDirectory() as directory:
            result = json.loads(self.run_cli(directory, "--db", ":memory:", "design a cache layer"))
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["expert"], "architect")
            self.assertEqual(list(Path(directory).iterdir()), [])

    @staticmethod
    def run_cli(directory, *args):
        return subprocess.check_output(
            [sys.executable, "-m", "forgemind", *args],
            cwd=directory, env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            stderr=subprocess.PIPE, text=True, timeout=15,
        )
