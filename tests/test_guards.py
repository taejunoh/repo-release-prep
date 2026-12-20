"""Exercise the real runner with harmless, disposable canaries."""

import json
from pathlib import Path
import shutil
import secrets
import subprocess
import sys
import tempfile
import unittest

SCRIPT = (
    Path(__file__).resolve().parents[1] / "skills/repo-release-prep/scripts/prep.py"
)


class GuardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = self.base / "sample"
        self.repo.mkdir()
        self.out = self.base / "out"
        self.git("init", "-q")
        (self.repo / "LICENSE").touch()
        (self.repo / "README.md").write_text("## Usage\nHello\n")
        self.commit()

    def git(self, *args):
        subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "user.name=Example",
                "-c",
                "user.email=test@example.org",
                *args,
            ],
            cwd=self.repo,
            check=True,
        )

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "test")

    def call(self, *args):
        return subprocess.run(
            [sys.executable, "-B", SCRIPT, self.repo, self.out, *args],
            capture_output=True,
        )

    def test_checks_can_share_scratch_but_not_modify_outside(self):
        outside = self.base / "outside"
        outside.write_text("untouched")

        def check(key, code):
            return (
                "--check",
                json.dumps(
                    [
                        key,
                        sys.executable,
                        "-B",
                        "-c",
                        "from pathlib import Path;" + code,
                    ]
                ),
            )

        proc = self.call(
            *check("first", "Path('ok').touch();Path.home().joinpath('ok').touch()"),
            *check(
                "read", "assert Path('ok').exists() and (Path.home()/'ok').exists()"
            ),
            # Bubblewrap may provide a writable, empty /tmp at the same path.
            # Try to modify the existing host file, never create a private copy.
            *check("escape", f"Path({str(outside)!r}).open('r+').write('changed')"),
        )
        self.assertEqual(outside.read_text(), "untouched")
        self.assertEqual(proc.returncode, 2)
        checks = json.loads((self.out / "report.json").read_text())["checks"]
        if sys.platform == "linux" and checks["first"] != "PASS":
            self.assertNotEqual(checks["escape"], "PASS")
            self.skipTest("Linux guard unavailable on this host")
        self.assertEqual(checks["first"], "PASS")
        self.assertEqual(checks["read"], "PASS")
        self.assertNotEqual(checks["escape"], "PASS")

    def test_missing_scanner_stops_before_draft(self):
        import os

        bindir = self.base / "bin"
        bindir.mkdir()
        (bindir / "git").symlink_to(shutil.which("git"))
        proc = subprocess.run(
            [sys.executable, "-B", SCRIPT, self.repo, self.out, "--scan-secrets"],
            env=dict(os.environ, PATH=str(bindir)),
            capture_output=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(
            json.loads((self.out / "report.json").read_text())["secret_scan"],
            "UNAVAILABLE",
        )
        self.assertFalse((self.out / "README.candidate.md").exists())

    @unittest.skipUnless(shutil.which("gitleaks"), "optional Gitleaks")
    def test_history_only_detection_without_disclosing_value(self):
        fake = "ghp_" + secrets.token_hex(18)
        f = self.repo / "old.txt"
        f.write_text('token = "' + fake + '"\n')
        self.commit()
        f.unlink()
        self.commit()
        proc = self.call(
            "--scan-secrets", "--check", json.dumps(["never", sys.executable, "-V"])
        )
        self.assertEqual(proc.returncode, 1)
        files = list(self.out.iterdir())
        self.assertEqual({p.name for p in files}, {"report.json", "report.md"})
        data = json.loads((self.out / "report.json").read_text())
        self.assertEqual(data["secret_scan"], "REVIEW")
        self.assertNotIn(
            fake.encode(),
            proc.stdout + proc.stderr + b"".join(p.read_bytes() for p in files),
        )
