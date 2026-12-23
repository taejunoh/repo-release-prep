"""Exercise the real runner with harmless, disposable canaries."""

import importlib.util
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

    def test_scan_starts_from_every_commit_git_can_list(self):
        spec = importlib.util.spec_from_file_location("prep", SCRIPT)
        prep = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(prep)

        def output(repo, *args):
            return subprocess.check_output(["git", "-C", repo, *args], text=True)

        def change(name):
            (self.repo / name).touch()
            self.commit()

        main, linked, moved = self.repo, self.base / "linked", self.base / "moved"
        for name in ("tagged", "stashed", "detached"):
            self.git("checkout", "-qb", name)
            change(name)
            self.git("checkout", "-q", "-")
        self.git("tag", "-am", "test", "kept", "tagged")
        self.git("update-ref", "refs/stash", "stashed")
        self.git("worktree", "add", "-q", "--detach", str(linked), "detached")
        self.git("branch", "-qD", "tagged", "stashed", "detached")
        bare = self.base / "bare.git"
        self.git("clone", "-q", "--mirror", str(main), str(bare))

        def check(label, repo, commits):
            with self.subTest(label):
                common = output(
                    repo, "rev-parse", "--path-format=absolute", "--git-common-dir"
                )
                tips, complete = prep.history_tips(repo, Path(common.strip()))
                self.assertTrue(complete)
                expected = set(output(repo, "rev-list", "--all").split())
                self.assertEqual(len(expected), commits)
                self.assertEqual(
                    set(output(repo, "rev-list", *tips).split()), expected
                )

        check("main", main, 4)
        check("linked worktree", linked, 4)
        check("bare", bare, 3)
        self.git("pack-refs", "--all")
        self.git("gc", "-q")
        check("packed", main, 4)
        (main / ".git/worktrees/linked").rename(moved)
        (moved / "commondir").write_text(str(main / ".git") + "\n")
        (linked / ".git").write_text(f"gitdir: {moved}\n")
        check("moved worktree metadata", linked, 4)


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

    def rev(self, name="HEAD"):
        out = subprocess.check_output(["git", "rev-parse", name], cwd=self.repo)
        return out.decode().strip()

    def fresh_repo(self, *args):
        """Start again so that the token lands in the root commit."""
        self.repo = self.base / "fresh"
        self.repo.mkdir()
        self.git("init", "-q", *args)
        (self.repo / "README.md").write_text("## Usage\nHello\n")

    def test_local_config_cannot_hide_findings(self):
        self.fresh_repo()
        self.leak()
        attributes = self.base / "attributes"
        attributes.write_text("* -diff\n")
        for key, value in (
            ("log.showRoot", "false"),
            ("core.bigFileThreshold", "1"),
            ("core.attributesFile", str(attributes)),
            ("color.ui", "always"),
            ("color.diff", "always"),
        ):
            with self.subTest(key):
                self.git("config", key, value)
                self.scan("REVIEW")
                self.git("config", "--unset", key)

    def test_info_attributes_cannot_hide_findings(self):
        self.leak()
        (self.repo / ".git/info").mkdir(exist_ok=True)
        (self.repo / ".git/info/attributes").write_text("* -diff\n")
        self.scan("REVIEW")

    def test_replace_ref_cannot_hide_findings(self):
        self.leak()
        self.git("replace", self.rev("HEAD:old.txt"), self.rev("HEAD:README.md"))
        self.scan("REVIEW")

    def test_grafts_cannot_hide_history(self):
        self.leak()
        self.remove_leak()
        (self.repo / ".git/info").mkdir(exist_ok=True)
        (self.repo / ".git/info/grafts").write_text(self.rev() + "\n")
        self.scan("REVIEW")

    def test_commit_graph_cannot_hide_history(self):
        self.leak()
        self.remove_leak()
        self.git("commit-graph", "write", "--reachable")
        graph = self.repo / ".git/objects/info/commit-graph"
        data = bytearray(graph.read_bytes())
        # The chunk table follows an 8-byte header: 4-byte id, 8-byte offset.
        table = {
            bytes(data[i : i + 4]): int.from_bytes(data[i + 4 : i + 12], "big")
            for i in range(8, 8 + 12 * data[6], 12)
        }
        oids = data[table[b"OIDL"] : table[b"CDAT"]]
        row = oids.index(bytes.fromhex(self.rev())) // 20
        # Each row is a tree id, two parent positions, then dates.
        parent = table[b"CDAT"] + row * 36 + 20
        data[parent : parent + 4] = (0x70000000).to_bytes(4, "big")  # no parent
        graph.chmod(0o600)
        graph.write_bytes(data)
        visible = subprocess.check_output(["git", "log", "--format=%H"], cwd=self.repo)
        self.assertEqual(visible.decode().split(), [self.rev()])
        self.scan("REVIEW")

    def test_broken_worktree_head_is_not_a_clean_scan(self):
        linked = self.base / "linked"
        self.git("worktree", "add", "-q", "--detach", str(linked))
        main, self.repo = self.repo, linked
        self.leak()
        head = main / ".git/worktrees/linked/HEAD"
        rev = head.read_text().strip()
        self.repo = main
        # A branch with this name must not stand in for the broken file.
        self.git("branch", "worktrees/linked/HEAD")
        for content in ("", rev[:20] + "\n", "ref: refs/heads/\n"):
            with self.subTest(content=len(content)):
                head.write_text(content)
                self.scan("UNAVAILABLE")

    def test_broken_ref_is_not_a_clean_scan(self):
        self.git("checkout", "-qb", "side")
        self.leak()
        self.git("checkout", "-q", "-")
        (self.repo / ".git/refs/heads/side").write_text("")
        self.scan("UNAVAILABLE")

    def test_unborn_and_dangling_refs_are_still_a_clean_scan(self):
        self.git("worktree", "add", "-q", "--detach", str(self.base / "linked"))
        head = self.repo / ".git/worktrees/linked/HEAD"
        head.write_text("ref: refs/heads/unborn\n")
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/x")
        self.scan("NO FINDINGS")

    def test_token_reachable_only_from_a_tag_or_stash(self):
        self.leak()
        self.git("tag", "-am", "test", "kept")
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.scan("REVIEW")
        self.git("tag", "-d", "kept")
        self.scan("NO FINDINGS")
        (self.repo / "README.md").write_text(self.fake + "\n")
        self.git("stash", "-q")
        self.scan("REVIEW")

    def test_sha256_repository(self):
        self.fresh_repo("--object-format=sha256")
        self.commit()
        self.scan("NO FINDINGS")
        self.leak()
        self.scan("REVIEW")

    def test_git_warnings_cannot_hide_findings(self):
        self.leak()
        # Git warns about the missing directory on every run, yet succeeds.
        info = self.repo / ".git/objects/info"
        info.mkdir(exist_ok=True)
        (info / "alternates").write_text(str(self.base / "gone") + "\n")
        self.scan("REVIEW")

    def test_harmless_git_warnings_are_still_a_clean_scan(self):
        self.git("config", "core.fsyncObjectFiles", "true")
        info = self.repo / ".git/objects/info"
        info.mkdir(exist_ok=True)
        (info / "alternates").write_text(str(self.base / "gone") + "\n")
        self.scan("NO FINDINGS")

    def test_worktree_metadata_outside_the_main_git_directory(self):
        linked, moved = self.base / "linked", self.base / "moved"
        self.git("worktree", "add", "-q", "--detach", str(linked))
        main, self.repo = self.repo, linked
        self.leak()
        (main / ".git/worktrees/linked").rename(moved)
        (moved / "commondir").write_text(str(main / ".git") + "\n")
        (linked / ".git").write_text(f"gitdir: {moved}\n")
        self.scan("REVIEW", linked)

    def test_refs_git_skips_silently_are_not_a_clean_scan(self):
        self.git("checkout", "-qb", "x/side")
        self.leak()
        self.git("checkout", "-q", "-")
        folder = self.repo / ".git/refs/heads/x"
        saved = self.base / "saved"

        def lock(path):
            mode = path.stat().st_mode
            path.chmod(0)
            return lambda: path.chmod(mode)

        def dangle(path):
            path.rename(saved)
            path.symlink_to(self.base / "gone")
            return lambda: (path.unlink(), saved.rename(path))

        for damage in (lock, dangle):
            for path in (folder, folder / "side"):
                with self.subTest(damage=damage.__name__, path=path.name):
                    restore = damage(path)
                    try:
                        self.scan("UNAVAILABLE")
                    finally:
                        restore()
        self.scan("REVIEW")

    def test_unsearchable_worktree_list_is_not_a_clean_scan(self):
        linked = self.base / "linked"
        self.git("worktree", "add", "-q", "--detach", str(linked))
        main, self.repo = self.repo, linked
        self.leak()
        listing = main / ".git/worktrees"
        self.addCleanup(listing.chmod, 0o755)
        listing.chmod(0o444)
        self.scan("UNAVAILABLE", main)
