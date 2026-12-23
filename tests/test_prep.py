import json
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import unittest

PREP = Path(__file__).resolve().parents[1] / "skills/repo-release-prep/scripts/prep.py"


class TestPrep(unittest.TestCase):
    def setUp(self):
        space = tempfile.TemporaryDirectory()
        self.addCleanup(space.cleanup)
        self.repo = Path(space.name) / "repo"
        self.repo.mkdir()
        self.out = self.repo.parent / "out"
        self.git("init", "-q")
        (self.repo / "LICENSE").write_text("fixture")
        (self.repo / "README.md").write_text(
            "# Example\n\n## Usage\n\n[Guide](guide.md)\n"
        )
        (self.repo / "guide.md").write_text("Steps")
        self.commit()

    def git(self, *args):
        sp.run(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=test@example.org",
                *args,
            ],
            cwd=self.repo,
            check=True,
        )

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")

    def call(self, *args):
        return sp.run(
            [sys.executable, "-B", PREP, self.repo, self.out, *args],
            capture_output=True,
        ).returncode

    def report(self):
        return json.loads((self.out / "report.json").read_text())

    def test_snapshot_ignores_replace_refs(self):
        (self.repo / "other").write_text("# Replaced\n")
        self.commit()
        self.git("replace", "HEAD:README.md", "HEAD:other")
        self.call()
        candidate = (self.out / "README.candidate.md").read_text()
        self.assertIn("# Example", candidate)
        self.assertNotIn("# Replaced", candidate)

    def test_only_committed(self):
        (self.repo / "guide.md").unlink()
        self.assertEqual(self.call(), 0)
        self.assertEqual(self.report()["status"], "STATIC ONLY")
        self.assertFalse((self.repo / "guide.md").exists())

    def test_missing_link(self):
        (self.repo / "guide.md").unlink()
        self.commit()
        self.assertEqual(self.call(), 1)
        self.assertIn("guide.md", str(self.report()["issues"]))

    def test_collision(self):
        self.out.mkdir()
        self.assertEqual(self.call(), 2)
        self.assertFalse(list(self.out.iterdir()))

    def test_symlink(self):
        (self.repo / "other").symlink_to("../outside")
        self.commit()
        self.assertNotEqual(self.call(), 0)
        self.assertFalse((self.out / "report.json").exists())

    def test_failed_check(self):
        self.assertEqual(
            self.call(
                "--check",
                json.dumps(["fake", sys.executable, "-c", "raise SystemExit(3)"]),
            ),
            2,
        )
        self.assertEqual(self.report()["status"], "CHECK FAILED")
        self.assertNotIn("Local checks", (self.repo / "README.md").read_text())
        self.assertIn("Local checks", (self.out / "README.candidate.md").read_text())

    def test_invalid_check_name(self):
        self.assertEqual(self.call("--check", '["../write","unused"]'), 2)
        self.assertFalse(self.out.exists())
