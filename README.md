<h1 align="center">repo-release-prep</h1>

<p align="center"><strong>Can a new contributor run your project?</strong><br>
Rehearse a release or private handoff against a clean copy of your latest commit.</p>

<p align="center">
  <a href="#install"><img src="assets/install.svg" alt="Install" height="40"></a>
  <a href="#demo"><img src="assets/watch.svg" alt="Watch demo" height="40"></a>
  <a href="#usage"><img src="assets/guide.svg" alt="Documentation" height="40"></a>
</p>

<p align="center">
  <a href="https://github.com/taejunoh/repo-release-prep/actions/workflows/tests.yml"><img src="https://github.com/taejunoh/repo-release-prep/actions/workflows/tests.yml/badge.svg?branch=main" alt="Tests on main"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-556177" alt="MIT license"></a>
  <a href="#install"><img src="https://img.shields.io/badge/python-3.10%2B-326893" alt="Python 3.10+"></a>
  <a href="#limits-and-privacy"><img src="https://img.shields.io/badge/execution-local-28705b" alt="Local execution"></a>
  <a href="https://repofinch.com/repos/taejunoh/repo-release-prep"><img src="https://img.shields.io/badge/RepoFinch-b43e0d" alt="RepoFinch"></a>
  <a href="https://skills.sh/taejunoh/repo-release-prep/repo-release-prep"><img src="https://img.shields.io/badge/Skills.sh-383c49" alt="Skills.sh"></a>
</p>

<p align="center"><a href="#agent-support">Compare agent support</a> · <a href="#private-handoff">Private handoff</a> · <a href="#usage">Read results</a></p>

<a id="demo"></a>


![A missing README link triggers a review. After the guide is committed, the check runs one test and passes.](assets/demo.gif)

A terminal replay of two real runs on a sample repository. Paths are shortened. The developer supplies the fix and chooses which tests to run.

## Install

Use Git and Python 3.10+ on macOS or Linux. To install with the Skills CLI, run

```sh
npx skills add taejunoh/repo-release-prep --skill repo-release-prep
```

For a local installation or to run the scripts directly, clone the repository and review [the installer](install.py).

```sh
git clone https://github.com/taejunoh/repo-release-prep.git
cd repo-release-prep
python3 -B install.py codex
python3 -B install.py --check codex
```

Replace `codex` with a name from [Agent support](#agent-support) or use `all`. The installer leaves differing copies untouched. Start a new session after installation.

## Private handoff

For confidential projects, use the standalone command locally. From this checkout, replace the example path and choose a new output directory outside the repository.

```sh
PREP=skills/repo-release-prep/scripts/prep.py
python3 -B "$PREP" /path/to/internal-repo "$TMPDIR/internal-review" --private
```

Only `report.md` and `report.json` remain. They omit the project name, revision, filenames, tool output and command labels. Check numbers follow the order of your arguments. Private mode skips the public license requirement, README draft and patch. It rejects `--preview`. Keep summaries internal because they still include counts and findings.

## Usage

Try a public review on this checkout. Use an installed Gitleaks v8 with the git subcommand for the public workflow. The static review runs no project commands.

```sh
python3 -B skills/repo-release-prep/scripts/prep.py . "$TMPDIR/public-review" --scan-secrets
```

The optional CLI flag `--scan-secrets` checks locally reachable Git history using built-in Gitleaks rules. It discards scanner output. A finding or incomplete scan stops the run with only status reports and exit 1. Without this flag the scan reads `NOT RUN`. Private reviews can use the same gate. A clean result does not cover uncommitted changes or guarantee a safe release.

The scan reads `UNAVAILABLE` when it cannot vouch for the whole history. Causes include a missing scanner, a Git error, a timeout after 120 seconds, a partial clone with missing files, a damaged branch or worktree reference, or a shallow clone with no findings in its visible commits. For a shallow clone, run `git fetch --unshallow` first. In GitHub Actions, set `fetch-depth: 0` on the checkout step. Merge commits are compared with their first parent, which requires Git 2.31 or later. The repository's own Git settings, attributes, grafts and replacement objects do not affect the scan.

Open `report.md` for findings. Compare `README.candidate.md` and `README.patch` with your original. When checks run, the draft includes a table of exit statuses. The helper never applies it.

| Status | Exit | Meaning |
| --- | --- | --- |
| STATIC ONLY | 0 | File checks passed. No project commands ran. |
| CHECKS PASSED | 0 | Selected commands exited successfully. Review what they covered. |
| REVIEW | 1 | Inspect the findings or a blocked preview. |
| CHECK FAILED | 2 | A command failed or was blocked. |

An invocation error can also exit with 2. A missing report means the run was incomplete.

### Test a trusted project

Supply an explicit argument list for each reviewed command. The following example runs this repository's tests in a disposable copy.

```sh
python3 -B skills/repo-release-prep/scripts/prep.py . "$TMPDIR/test-review" --scan-secrets \
  --check '["tests","python3","-B","-m","unittest","discover","-s","tests"]'
```

Commands share a temporary home and working copy. Checks require macOS sandbox-exec or Linux Bubblewrap (bwrap) with namespace support. The guard blocks network access and restricts writes to disposable storage. Checks fail closed if the guard cannot run. Host files may still be readable. Never run untrusted code.

### Preview a public README

Append `--preview` to a public review with Chrome, Playwright and markdown-it-py installed. Four offline screenshots show the top of the draft at 390 and 1024 pixels in light and dark modes. Remote badges appear as text.

For a silent eight-second GIF, use existing FFmpeg and ffprobe installations.

```sh
python3 -B skills/repo-release-prep/scripts/media.py demo.mp4 "$TMPDIR/preview.gif"
```

## Agent support

| Agent | Installer name | Installed files | Local static check |
| --- | --- | --- | --- |
| <img src="assets/agents/codex.svg" width="22" height="22" align="absmiddle" alt=""> Codex | `codex` | Verified | Passed |
| <img src="assets/agents/claude.svg" width="22" height="22" align="absmiddle" alt=""> Claude Code | `claude` | Verified | Passed |
| <img src="assets/agents/gemini.svg" width="22" height="22" align="absmiddle" alt=""> Gemini CLI | `gemini` | Verified | Passed |
| <img src="assets/agents/grok.svg" width="22" height="22" align="absmiddle" alt=""> Grok Build | `grok` | Verified | Passed |
| <img src="assets/agents/antigravity.svg" width="22" height="22" align="absmiddle" alt=""> Antigravity CLI | `antigravity` | Verified | Passed |

Each installation was checked against the source in a temporary home on macOS. We ran the installed Python helper directly on a sample repository. Live agent invocation was not tested. In Codex, select `$repo-release-prep` in a fresh session.

## Limits and privacy

- The local scripts require no model API or paid service. Your agent may send context to its provider. Use the standalone private command when source must stay local.
- The CLI generates a public draft unless you specify `--private`. Public logs, screenshots and drafts may contain sensitive information. No files are uploaded by the helper.
- Only committed files are checked. Symlinks, submodules and snapshots over 256 MiB are rejected. Link and sensitive filename checks are heuristic. Review distribution rights and external links separately.

## Development

Run `python3 -B -m unittest discover -s tests` to check disposable repositories, private output and installation behavior. See the [skill instructions](skills/repo-release-prep/SKILL.md) for the review workflow.

## License

[MIT](LICENSE) © 2026 Taejun Oh · Agent logos from [Lobe Icons](https://github.com/lobehub/lobe-icons) ([MIT](assets/agents/LICENSE)).
