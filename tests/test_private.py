"""Private artifacts must omit paths, source text and even operator labels."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = (
    Path(__file__).resolve().parents[1] / "skills/repo-release-prep/scripts/prep.py"
)


class PrivateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "secret-project"
        self.repo.mkdir()
        self.out = self.root / "secret-output"
        self.git("init", "-q")
        (self.repo / "README.md").write_text("# secret-product\n\n## Usage\n\nExample")
        (self.repo / "secret-demo.mp4").touch()
        (self.repo / ".github/workflows").mkdir(parents=True)
        (self.repo / ".github/workflows/secret-team.yml").touch()
        self.commit()

    def git(self, *args):
        return subprocess.check_output(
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
        )

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")

    def invoke(self, *args):
        r = subprocess.run(
            [sys.executable, "-B", SCRIPT, self.repo, self.out, "--private", *args],
            capture_output=True,
        )
        evidence = r.stdout + r.stderr
        if self.out.exists():
            self.assertEqual(
                {p.name for p in self.out.iterdir()}, {"report.md", "report.json"}
            )
            self.assertEqual(self.out.stat().st_mode & 0o077, 0)
            evidence += b"".join(p.read_bytes() for p in self.out.iterdir())
        self.assertNotIn(b"secret-", evidence)
        self.assertNotIn(self.git("rev-parse", "HEAD").strip()[:12], evidence)
        return r.returncode

    def test_internal_project_does_not_require_public_license(self):
        self.assertEqual(self.invoke(), 0)

    def test_private_findings(self):
        (self.repo / "README.md").write_text("## Usage\n[Internal](secret-link.md)")
        (self.repo / ".env").write_text("secret-value")
        self.commit()
        self.assertEqual(self.invoke(), 1)
        self.assertGreaterEqual(
            len(json.loads((self.out / "report.json").read_text())["issues"]), 2
        )

    def test_no_raw_log_even_on_failure(self):
        command = json.dumps(
            ["secret-check", sys.executable, "-c", "print('secret-message');exit(1)"]
        )
        self.assertEqual(self.invoke("--check", command), 2)

    def test_no_screenshots(self):
        self.assertEqual(self.invoke("--preview"), 2)
        self.assertFalse(self.out.exists())
