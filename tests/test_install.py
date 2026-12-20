import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class InstallerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = dict(os.environ, HOME=tmp.name)
        for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
            self.env.pop(key, None)

    def install(self, *args, status=0):
        result = subprocess.run(
            [sys.executable, "-B", ROOT / "install.py", *args],
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        return result.stderr

    def target(self, agent):
        if agent == "antigravity":
            return self.home / ".gemini/config/skills/repo-release-prep"
        return self.home / f".{agent}" / "skills" / "repo-release-prep"

    def test_all_and_check(self):
        self.install("--check", "all", status=1)
        self.assertFalse(list(self.home.iterdir()))
        self.install("all")
        for agent in ("codex", "claude", "gemini", "grok", "antigravity"):
            target = self.target(agent)
            self.assertEqual(
                (target / "SKILL.md").read_bytes(),
                (ROOT / "skills/repo-release-prep/SKILL.md").read_bytes(),
            )
            self.assertTrue((target / "scripts/prep.py").is_file())
            self.assertFalse(list(target.rglob("__pycache__")))
        self.install("all", "--check")
        self.install("all")

    def test_antigravity_and_gemini_are_independent(self):
        self.install("antigravity")
        skill = self.target("antigravity") / "SKILL.md"
        self.assertTrue(skill.is_file())
        self.assertFalse(self.target("gemini").exists())
        self.install("--check", "antigravity")
        skill.write_text("local edits")
        self.install("antigravity", status=1)
        self.install("all", status=1)
        self.assertFalse(self.target("gemini").exists())
        self.install("gemini")
        self.install("--check", "gemini")
        self.assertTrue((self.target("gemini") / "SKILL.md").is_file())
        self.assertEqual(skill.read_text(), "local edits")
        self.install("--check", "antigravity", status=1)

    def test_custom_roots(self):
        self.env.update(
            CODEX_HOME=str(self.home / "a"), CLAUDE_CONFIG_DIR=str(self.home / "b")
        )
        self.install("codex", "claude")
        self.assertEqual(set(self.home.iterdir()), {self.home / "a", self.home / "b"})
        for name in ("a", "b"):
            self.assertTrue(
                (self.home / name / "skills/repo-release-prep/SKILL.md").is_file()
            )

    def test_conflict_prevents_all_writes(self):
        self.install("grok")
        skill = self.target("grok") / "SKILL.md"
        skill.write_text("changed")
        self.assertIn("move it aside", self.install("all", status=1))
        self.assertEqual(skill.read_text(), "changed")
        self.assertFalse(self.target("codex").exists())
        self.install("grok", "--check", status=1)

    def test_refuses_symlink(self):
        target = self.target("gemini")
        target.parent.mkdir(parents=True)
        other = self.home / "other"
        other.mkdir()
        target.symlink_to(other)
        self.install("gemini", status=1)
        self.assertEqual(list(other.iterdir()), [])

    def test_shared_roots(self):
        shared = self.home / "shared"
        shared.mkdir()
        alias = self.home / "alias"
        alias.symlink_to(shared, target_is_directory=True)
        self.env.update(CODEX_HOME=str(shared), CLAUDE_CONFIG_DIR=str(alias))
        self.install("codex", "claude")
        self.install("--check", "codex", "claude")
        self.assertEqual(len(list(shared.rglob("SKILL.md"))), 1)
