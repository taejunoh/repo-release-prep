"""Exercise the real runner with harmless, disposable canaries."""

import json
import os
from pathlib import Path
import shutil
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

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


@unittest.skipUnless(shutil.which("gitleaks"), "optional Gitleaks")
class SuppressionTests(unittest.TestCase):
    """The scanned repository must not be able to silence its own findings."""

    setUp, git, commit = GuardTests.setUp, GuardTests.git, GuardTests.commit

    def leak(self, suffix=""):
        """Commit a fake token and return the fingerprint Gitleaks gives it."""
        self.fake = "ghp_" + secrets.token_hex(18)
        (self.repo / "old.txt").write_text(self.fake + suffix + "\n")
        self.commit()
        rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo)
        return rev.decode().strip() + ":old.txt:github-pat:1\n"

    def scan(self, expected, repo=None):
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                SCRIPT,
                repo or self.repo,
                self.out,
                "--scan-secrets",
            ],
            capture_output=True,
        )
        files = [p for p in self.out.rglob("*") if p.is_file()]
        saved = b"".join(p.read_bytes() for p in files)
        report = json.loads((self.out / "report.json").read_text())
        shutil.rmtree(self.out)
        self.assertEqual(report["secret_scan"], expected)
        if hasattr(self, "fake"):
            leaked = self.fake.encode() in proc.stdout + proc.stderr + saved
            self.assertFalse(leaked, "token value was disclosed")

    def tree(self):
        return {
            p: (p.lstat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in self.base.rglob("*")
        }

    def test_clean_history_has_no_findings(self):
        self.scan("NO FINDINGS")

    def test_committed_ignore_file(self):
        fingerprint = self.leak()
        self.scan("REVIEW")
        (self.repo / ".gitleaksignore").write_text(fingerprint)
        self.commit()
        self.scan("REVIEW")

    def test_allow_everything_config(self):
        self.leak()
        (self.repo / ".gitleaks.toml").write_text(
            "[extend]\nuseDefault = true\n[allowlist]\npaths = ['''.*''']\n"
        )
        self.commit()
        self.scan("REVIEW")

    def test_inline_allow_comment(self):
        self.leak(" # gitleaks:allow")
        self.scan("REVIEW")

    def test_attributes_hiding_diffs(self):
        (self.repo / ".gitattributes").write_text("* -diff\n")
        self.leak()
        self.scan("REVIEW")

    def test_relative_order_file_does_not_stop_the_scan(self):
        (self.repo / "order").write_text("*.txt\n")
        self.leak()
        self.git("config", "diff.orderFile", "order")
        self.scan("REVIEW")

    def test_linked_worktrees_keep_coverage_and_stay_untouched(self):
        linked = self.base / "linked"
        self.git("worktree", "add", "-q", "--detach", str(linked))
        main, self.repo = self.repo, linked
        # Only the linked worktree's detached HEAD reaches this commit.
        fingerprint = self.leak()
        for root in (main, linked):
            (root / ".gitleaksignore").write_text(fingerprint)
        before = self.tree()
        self.scan("REVIEW", main)
        self.scan("REVIEW", linked)
        after = self.tree()
        changed = {p for p in before | after if before.get(p) != after.get(p)}
        self.assertEqual(changed, set())

    def remove_leak(self):
        self.git("rm", "-q", "old.txt")
        self.git("commit", "-qm", "remove")

    def merge(self, resolution):
        """Merge two conflicting branches and commit the given resolution."""
        shared = self.repo / "shared.txt"
        self.git("checkout", "-qb", "side")
        shared.write_text("side\n")
        self.commit()
        self.git("checkout", "-q", "-")
        shared.write_text("main\n")
        self.commit()
        self.git("merge", "-q", "--no-commit", "-s", "ours", "side")
        shared.write_text(resolution + "\n")
        self.commit()

    def clone(self, *args):
        self.git("config", "uploadpack.allowFilter", "true")
        copy = self.base / "copy"
        self.git("clone", "-q", *args, self.repo.as_uri(), str(copy))
        return copy

    def test_git_wrapper_found_through_path(self):
        wrapper = self.base / "wrapper" / "git"
        wrapper.parent.mkdir()
        # Finds the next git on PATH, as version manager wrappers do.
        wrapper.write_text(
            "#!/bin/sh\n"
            f"echo >> '{self.base}/calls'\n"
            f"[ $(wc -l < '{self.base}/calls') -lt 50 ] || exit 1\n"
            f'PATH=$(printf %s "$PATH" | sed \'s#{wrapper.parent}:##\') exec git "$@"\n'
        )
        wrapper.chmod(0o700)
        path = str(wrapper.parent) + os.pathsep + os.environ["PATH"]
        with mock.patch.dict(os.environ, PATH=path):
            self.scan("NO FINDINGS")

    def test_output_path_that_would_split_path_is_rejected(self):
        self.out = self.base / f"o{os.pathsep}ut"
        proc = GuardTests.call(self, "--scan-secrets")
        self.assertEqual(proc.returncode, 2)
        self.assertIn(b"without", proc.stderr)
        self.assertFalse(self.out.exists())

    def test_missing_blob_is_not_a_clean_scan(self):
        self.leak()
        blob = subprocess.check_output(
            ["git", "rev-parse", "HEAD:old.txt"], cwd=self.repo, text=True
        ).strip()
        self.remove_leak()
        (self.repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
        self.scan("UNAVAILABLE")

    def test_partial_clone_is_not_a_clean_scan(self):
        self.leak()
        self.remove_leak()
        self.scan("UNAVAILABLE", self.clone("--filter=blob:none"))

    def test_token_added_only_by_a_merge(self):
        self.fake = "ghp_" + secrets.token_hex(18)
        self.merge(self.fake)
        self.scan("REVIEW")

    def test_clean_merge_has_no_findings(self):
        self.merge("both")
        self.scan("NO FINDINGS")

    def test_shallow_clone_is_not_a_clean_scan(self):
        self.leak()
        self.remove_leak()
        self.scan("UNAVAILABLE", self.clone("--depth=1"))

    def test_shallow_clone_still_reports_visible_findings(self):
        self.leak()
        self.scan("REVIEW", self.clone("--depth=1"))
