"""Offline release rehearsal. Never run commands inferred from a repository."""

import argparse
import html
import difflib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess as sp
import sys
import tempfile
from urllib.parse import unquote, urlsplit


def git(root, *args, stderr=sp.PIPE):
    return sp.check_output(
        ["git", "-C", root, *args],
        stderr=stderr,
        env={
            "HOME": str(Path.home()),
            "PATH": os.environ["PATH"],
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ALLOW_PROTOCOL": "file",
        },
    )


def snapshot(repo, root):
    rev = git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    entries = git(repo, "ls-tree", "-rz", "-l", rev)
    total = 0
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        info, name = entry.split(b"\t", 1)
        mode, kind, oid, size = info.split()
        rel = Path(os.fsdecode(name))
        if (
            mode not in (b"100644", b"100755")
            or rel.is_absolute()
            or ".." in rel.parts
            or ".git" in rel.parts
        ):
            raise ValueError(
                "Snapshot needs manual review (symlink, submodule or unsafe path)"
            )
        total += int(size)
        if total > 256 * 1024**2:
            raise ValueError("Snapshot exceeds 256 MiB")
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as f:
            f.write(git(repo, "cat-file", "blob", oid.decode()))
        if mode == b"100755":
            target.chmod(0o700)
    return rev


def inspect(root, private=False):
    paths = {f.relative_to(root).as_posix() for f in root.rglob("*") if f.is_file()}
    types = [
        label
        for label, markers in {
            "Agent skill": ["SKILL.md"],
            "Node": ["package.json"],
            "Python": ["pyproject.toml", ".py"],
            "Rust": ["Cargo.toml"],
            "Go": ["go.mod"],
            "Mobile": ["AndroidManifest.xml", ".xcodeproj/project.pbxproj"],
            "Web": ["index.html", "next.config.js"],
            "MCP": ["mcp.json", "server.json"],
        }.items()
        if any(path.endswith(tuple(markers)) for path in paths)
    ]
    issues = []
    if not private and not any(
        p.upper() in ("LICENSE", "LICENSE.MD", "LICENSE.TXT", "COPYING") for p in paths
    ):
        issues.append("Confirm distribution rights and add the project license.")
    if any(
        Path(p).name in (".env", "id_rsa", "id_ed25519", ".npmrc")
        or p.endswith((".pem", ".p12", ".key", ".env.local"))
        for p in paths
    ):
        issues.append("Review potentially sensitive tracked files before sharing.")
    md = root / "README.md"
    text = md.read_text(encoding="utf-8") if md.is_file() else ""
    if not text.strip():
        issues.append("Write a README with one reproducible example.")
    if not re.search(
        r"(?im)^#+ .*?(install|quick ?start|get started|setup|usage)", text
    ):
        issues.append("Give new users a first command.")
    if not re.search(
        r"(?im)^#+ .*?(demo|example|try it|results|usage)|!\[|<video", text
    ):
        issues.append("Show an example with the expected result.")
    body = re.sub(r"(?ms)^```.*?^```[^\n]*|<!--.*?-->", "", text)
    anchors = set(re.findall(r'(?:id|name)="([^"]+)"', body))
    for title in re.findall(r"(?m)^#+\s+(.+)$", body):
        anchors.add(re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-"))
    local = remote = 0
    for ref in set(re.findall(r'(?:\]\(|(?:src|href)=")([^"\s)]+)', body)):
        link = urlsplit(html.unescape(ref))
        if link.scheme or link.netloc:
            remote += 1
            continue
        local += 1
        if link.path:
            dest = (root / unquote(link.path)).resolve()
            if not dest.is_relative_to(root) or not dest.exists():
                issues.append(
                    "Check a missing or external local path."
                    if private
                    else "Check local path " + ref
                )
        elif unquote(link.fragment) not in anchors:
            issues.append(
                "Check a missing heading." if private else "Check heading " + ref
            )
    return dict(
        types=types or ["Other"],
        files=len(paths),
        local_links=local,
        external_unchecked=remote,
        issues=sorted(set(issues)),
        workflows=sorted(p for p in paths if p.startswith(".github/workflows/")),
        media=sorted(p for p in paths if p.lower().endswith((".mp4", ".gif", ".webm"))),
    )


def history_tips(repo, common):
    """Return the commits every ref and worktree reaches, and whether all were read."""

    def unreadable(error):
        raise error

    with tempfile.TemporaryFile() as err:
        refs = git(repo, "for-each-ref", "--format=%(objectname)", stderr=err)
        err.seek(0)
        # Git reports a broken ref only as a warning. Other warnings are harmless.
        complete = b"warning: ignoring " not in err.read()
    tips = set(refs.decode().split())
    # git log --all skips a worktree whose HEAD is broken without saying so.
    own = git(repo, "rev-parse", "--absolute-git-dir").removesuffix(b"\n")
    git_dirs = {common, Path(os.fsdecode(own))}
    linked = common / "worktrees"
    if os.path.lexists(linked):
        # Path.is_dir() would hide a permission error.
        git_dirs |= {d for d in linked.iterdir() if stat.S_ISDIR(d.stat().st_mode)}
    for git_dir in git_dirs:
        # Git also skips ref files and folders it cannot open. Raise instead.
        if (git_dir / "refs").exists():
            for folder, *names in os.walk(
                git_dir / "refs", onerror=unreadable, followlinks=True
            ):
                for name in sum(names, []):
                    os.stat(os.path.join(folder, name))
        head = "--git-dir=" + str(git_dir)
        try:
            tip = git(repo, head, "show-ref", "--verify", "--hash", "HEAD")
            tips.add(tip.decode().strip())
        except sp.CalledProcessError:
            try:
                # An unborn branch has no history to miss.
                git(repo, head, "symbolic-ref", "-q", "HEAD")
            except sp.CalledProcessError:
                complete = False
    return tips, complete


def isolated_git_dir(repo, common, work):
    """Create an empty Git directory that can only borrow the target's objects."""
    target = work / "history.git"
    kind = git(repo, "rev-parse", "--show-object-format").decode().strip()
    git(work, "init", "-q", "--bare", "--template=", "--object-format=" + kind, target)
    # The commit graph sits beside the objects and can misstate parents.
    git(work, "config", "--file", target / "config", "core.commitGraph", "false")
    # Without the boundary, Git would stop before showing the visible commits.
    if (common / "shallow").exists():
        shutil.copyfile(common / "shallow", target / "shallow")
    return target


def secret_scan(repo, work):
    """Ask an installed scanner for one status only. Never retain its output."""
    scanner = shutil.which("gitleaks")
    if not scanner:
        return "UNAVAILABLE"
    config = work / "defaults.toml"
    config.write_text("[extend]\nuseDefault = true\n")
    # Gitleaks always reads .gitleaksignore from its target. Git obeys config,
    # attributes, grafts and replace refs from its own directory. Give both
    # empty directories, and pass in the commits to read from the target.
    empty = work / "empty"
    empty.mkdir()
    try:
        common = git(
            repo, "rev-parse", "--path-format=absolute", "--git-common-dir"
        ).removesuffix(b"\n")
        common = Path(os.fsdecode(common))
        tips, complete = history_tips(repo, common)
        git_dir = isolated_git_dir(repo, common, work)
        # History below a shallow boundary is absent, so silence proves nothing.
        shallow = git(repo, "rev-parse", "--is-shallow-repository").strip()
        complete = complete and shallow == b"false"
    except (OSError, sp.CalledProcessError):
        return "UNAVAILABLE"
    tips_file = work / "tips"
    tips_file.write_text("".join(tip + "\n" for tip in sorted(tips)))
    # Gitleaks exits 0 even when its git log dies partway, for example on a
    # missing blob. Give it a git that leaves a marker only if log succeeds.
    log_ok = work / "log-ok"
    shim = work / "bin" / "git"
    shim.parent.mkdir()
    shim.write_text(
        "#!/bin/sh\n"
        # Restore PATH so a git that is itself a wrapper cannot find this shim.
        "PATH=$PREP_PATH\n"
        # Gitleaks runs "git -C <target> log ...".
        '[ "$3" = log ] || exec "$PREP_GIT" "$@"\n'
        # Gitleaks drops its findings if git log prints any warning. The exit
        # status alone decides whether the history was read.
        '"$PREP_GIT" "$@" < "$PREP_TIPS" 2> /dev/null || exit\n'
        ': > "$PREP_LOG_OK"\n'
    )
    shim.chmod(0o700)
    env = {
        "GIT_DIR": str(git_dir),
        "GIT_OBJECT_DIRECTORY": str(common / "objects"),
        "PATH": str(shim.parent) + os.pathsep + os.environ["PATH"],
        "PREP_GIT": os.path.abspath(shutil.which("git")),
        "PREP_PATH": os.environ["PATH"],
        "PREP_TIPS": str(tips_file),
        "PREP_LOG_OK": str(log_ok),
        "HOME": str(work),
        "TMPDIR": str(work),
        "GIT_ALLOW_PROTOCOL": "file",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ATTR_NOSYSTEM": "1",
    }
    try:
        rc = sp.run(
            [
                scanner,
                "git",
                "--config",
                str(config),
                "--redact=100",
                "--exit-code",
                "23",
                "--no-banner",
                "--no-color",
                "--ignore-gitleaks-allow",
                "--gitleaks-ignore-path",
                str(work),
                # git log shows no diff for merges by default. Gitleaks cannot
                # parse combined diffs, and remerge-diff writes to the target.
                "--log-opts=--stdin --diff-merges=first-parent",
                str(empty),
            ],
            cwd=work,
            env=env,
            stdin=sp.DEVNULL,
            stdout=sp.DEVNULL,
            stderr=sp.DEVNULL,
            timeout=120,
        ).returncode
    except (OSError, sp.TimeoutExpired):
        return "UNAVAILABLE"
    if rc == 23:
        return "REVIEW"
    return "NO FINDINGS" if rc == 0 and complete and log_ok.exists() else "UNAVAILABLE"


def check_guard(root, home):
    """Provide disposable writable directories, never a network-only fallback."""
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").exists():
        profile = """
        (version 1)
        (allow default)
        (deny network*)
        (deny file-write*)
        (deny file-read-data (subpath "/Users") (subpath "/private/var/root"))
        (allow file-read-data (subpath (param "PYRUNTIME")))
        (allow file-read-data file-write* (subpath (param "RUN"))
              (subpath (param "HOME")) (literal "/dev/null"))
        """
        return [
            "/usr/bin/sandbox-exec",
            "-D",
            f"RUN={root}",
            "-D",
            f"HOME={home}",
            "-D",
            f"PYRUNTIME={Path.home() / '.local/share/uv/python'}",
            "-p",
            profile,
        ]
    if sys.platform == "linux" and (bwrap := shutil.which("bwrap")):
        guard = [
            bwrap,
            "--unshare-all",
            "--die-with-parent",
            "--new-session",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--tmpfs",
            "/tmp",
        ]
        for path in ("/usr", "/bin", "/lib", "/lib64", "/etc", "/opt"):
            if Path(path).exists():
                guard += ["--ro-bind", path, path]
        return guard + [
            "--bind",
            str(root),
            str(root),
            "--bind",
            str(home),
            str(home),
            "--chdir",
            str(root),
            "--",
        ]
    return None


def run_checks(checks, root, out, private=False):
    """Run only operator-supplied argv. The guard is for trusted checks only."""
    home = root.parent / "home"
    home.mkdir()
    env = dict(
        PATH=os.environ["PATH"],
        HOME=str(home),
        USERPROFILE=str(home),
        TMPDIR=str(home),
        TMP=str(home),
        TEMP=str(home),
        LANG="en_US.UTF-8",
        PYTHONDONTWRITEBYTECODE="1",
        DISABLE_TELEMETRY="1",
        DO_NOT_TRACK="1",
        NODE_DISABLE_COMPILE_CACHE="1",
        npm_config_offline="true",
        CI="1",
        PIP_NO_INDEX="1",
    )
    guard = check_guard(root, home)
    results = {}
    for key, argv in checks.items():
        if not guard:
            results[key] = "BLOCKED (isolation unavailable)"
            continue
        with (
            open(os.devnull, "wb") if private else (out / (key + ".log")).open("xb")
        ) as log:
            try:
                proc = sp.run(
                    guard + argv,
                    env=env,
                    cwd=root,
                    stdin=sp.DEVNULL,
                    stdout=log,
                    stderr=sp.STDOUT,
                    timeout=120,
                )
                results[key] = (
                    "PASS"
                    if not proc.returncode
                    else f"FAILED (exit {proc.returncode})"
                )
            except (OSError, sp.TimeoutExpired) as exc:
                results[key] = "BLOCKED (" + type(exc).__name__ + ")"
    return results


def candidate(original, name, data, out):
    draft = (
        original
        or f"# {name}\n\n[Explain the first user outcome.]\n\n## Install\n\n[Add a reviewed setup command.]\n"
    )
    marker = "<!-- local-checks -->"
    end = "<!-- /local-checks -->"
    # Keep raw commands, paths and logs out of the public draft.
    if (
        draft.count(marker) == draft.count(end) == 1
        and draft.index(marker) < draft.index(end)
        and data["checks"]
    ):
        draft = (
            draft[: draft.index(marker)] + draft[draft.index(end) + len(end) :].lstrip()
        )
    if data["checks"] and marker not in draft and end not in draft:
        rows = [
            marker,
            "## Local checks",
            "",
            f"Snapshot `{data['commit'][:12]}`. Results reflect local command exit codes.",
            "",
            "| Check | Result |",
            "| --- | --- |",
        ]
        for key, value in data["checks"].items():
            if key == "tests" and value == "PASS":
                log = (out / "tests.log").read_text(errors="replace")
                found = re.search(r"^Ran (\d+) tests? in ", log, re.M)
                if found:
                    value += f" ({found[1]} tests run)"
            rows.append(f"| {key} | {value} |")
        rows += [end, "", ""]
        pos = re.search(r"(?im)^## (?:license|contributing|development)\s*$", draft)
        idx = pos.start() if pos else len(draft)
        draft = draft[:idx].rstrip() + "\n\n" + "\n".join(rows) + draft[idx:]
    (out / "README.candidate.md").write_text(draft, encoding="utf-8")
    patch = difflib.unified_diff(
        original.splitlines(True),
        draft.splitlines(True),
        fromfile="a/README.md" if original else "/dev/null",
        tofile="b/README.md",
    )
    (out / "README.patch").write_text("".join(patch), encoding="utf-8")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("repo", type=Path)
    p.add_argument("out", type=Path, help="New local directory outside the repository")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument(
        "--private",
        action="store_true",
        help="Internal handoff. Only redacted summaries, no logs, patches or screenshots",
    )
    modes.add_argument("--preview", action="store_true")
    p.add_argument(
        "--check",
        action="append",
        default=[],
        metavar="JSON",
        help='Reviewed local argv, e.g. ["tests","python3","-B","-m","unittest"]',
    )
    p.add_argument(
        "--scan-secrets",
        action="store_true",
        help="Require a local Gitleaks history check before preparing artifacts",
    )
    args = p.parse_args()
    if args.private:
        import contextlib

        # Git diagnostics and Python exceptions can contain project names or paths.
        with open(os.devnull, "w") as sink, contextlib.redirect_stderr(sink):
            try:
                return prepare(args, p)
            except (OSError, ValueError, RuntimeError, sp.SubprocessError):
                print(
                    "Private check incomplete. Check the Git root, snapshot and output location."
                )
                return 2
    return prepare(args, p)


def prepare(args, p):
    repo, out = args.repo.resolve(), args.out.resolve()
    if not repo.is_dir() or git(repo, "rev-parse", "--show-prefix").strip():
        p.error("Choose the Git working tree root")
    if out.is_relative_to(repo) or out.exists() or args.out.is_symlink():
        p.error("Use a new directory outside the project")
    if args.scan_secrets and os.pathsep in str(out):
        # The scan puts a directory below this one on PATH.
        p.error(f"Use an output path without {os.pathsep!r} for --scan-secrets")
    checks = {}
    for raw in args.check:
        try:
            cmd = json.loads(raw)
        except ValueError:
            p.error("Expected JSON argv for --check")
        if (
            not isinstance(cmd, list)
            or len(cmd) < 2
            or not all(isinstance(v, str) for v in cmd)
            or not re.fullmatch("[a-z][a-z0-9-]{0,40}", cmd[0])
            or cmd[0] in checks
        ):
            p.error("Each check needs a unique lowercase label and argv")
        checks[cmd[0]] = cmd[1:]
    out.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=out) as work:
        scan = secret_scan(repo, Path(work)) if args.scan_secrets else "NOT RUN"
        if scan in {"REVIEW", "UNAVAILABLE"}:
            data = dict(
                status="REVIEW",
                secret_scan=scan,
                checks={},
                preview="NOT RUN",
                mode="private" if args.private else "public",
                issues=[
                    "Scan needs local review. No artifacts or commands were produced."
                ],
            )
            (out / "report.json").write_text(json.dumps(data, indent=2) + "\n")
            (out / "report.md").write_text(
                f"# REVIEW\n\nLocal history scan — {scan}. Checks and drafts skipped.\n"
            )
            print("REVIEW", scan)
            return 1
        root = Path(work) / "source"
        root.mkdir()
        rev = snapshot(repo, root)
        data = dict(commit=rev, secret_scan=scan, **inspect(root, private=args.private))
        if args.private:
            for field in ("commit", "media", "workflows", "types"):
                del data[field]
            checks = {f"check-{i}": argv for i, argv in enumerate(checks.values(), 1)}
        original = (
            (root / "README.md").read_text(encoding="utf-8")
            if (root / "README.md").exists()
            else ""
        )
        # Preview the actual draft against pristine assets, even when tests edit files.
        test_root = Path(work) / "run"
        if checks:
            shutil.copytree(root, test_root)
        data["checks"] = (
            run_checks(checks, test_root, out, args.private) if checks else {}
        )
        if not args.private:
            candidate(original, repo.name, data, out)
            shutil.copyfile(out / "README.candidate.md", root / "README.md")
        data["preview"] = "NOT RUN"
        if args.preview and (root / "README.md").is_file():
            try:
                from preview import render

                errors = render(root, out)
                data["issues"].extend(errors)
                data["preview"] = "REVIEW" if errors else "PASS"
            except Exception as exc:
                data["preview"] = "BLOCKED (" + type(exc).__name__ + ")"
                print("Preview unavailable:", str(exc)[:180], file=sys.stderr)
    failed = any(v != "PASS" for v in data["checks"].values())
    review = bool(data["issues"] or (args.preview and data["preview"] != "PASS"))
    status = (
        "CHECK FAILED"
        if failed
        else "REVIEW"
        if review
        else "CHECKS PASSED"
        if checks
        else "STATIC ONLY"
    )
    data["status"] = status
    data["mode"] = "private" if args.private else "public"
    (out / "report.json").write_text(json.dumps(data, indent=2) + "\n")
    lines = [
        "# Internal handoff" if args.private else "# " + repo.name,
        "",
        f"**{status}**"
        if args.private
        else f"**{status}** · `{rev[:12]}` · " + ", ".join(data["types"]),
        "",
        "## Evidence",
        "- Local Git history scan — " + scan,
        "",
        f"- Local README targets inspected — {data['local_links']}",
        f"- Remote references left unchecked — {data['external_unchecked']}",
        "- Offline README preview — " + data["preview"],
    ]
    lines += [f"- {k} — {v}" for k, v in data["checks"].items()] or [
        "- No project commands run"
    ]
    lines += ["", "## Review before sharing", ""]
    lines += ["- " + i for i in data["issues"]]
    if args.private:
        lines += [
            "- Only committed files were inspected. Check internal access and setup requirements.",
            "- Checks are numbered in invocation order. Only exit status was retained.",
        ]
    else:
        lines += [
            "- Confirm installation, output, license terms and any unverifiable claims.",
            "- Review captures and logs for sensitive content. Only committed files were inspected.",
            "- No remote link, package registry, device or live agent validation is implied.",
        ]
    (out / "report.md").write_text("\n".join(lines) + "\n")
    print(status, "Private summaries saved." if args.private else out / "report.md")
    return 2 if failed else 1 if review else 0


if __name__ == "__main__":
    sys.exit(main())
