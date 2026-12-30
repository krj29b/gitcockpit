# gitcockpit

**A keyboard-driven Git client for the terminal.** Review diffs, stage files, commit changes, switch branches, and keep track of follow-up work in one place.

Built with [Textual](https://textual.textualize.io/) and [Rich](https://rich.readthedocs.io/). GitCockpit runs Git commands in your working copy. You can use it with a local repository even if you have no GitHub account.

[Quick start](#quick-start) · [Keyboard shortcuts](#keyboard-shortcuts) · [Issue tracking](#issue-tracking) · [Development](#development)

## Quick start

You'll need **Python 3.12 or newer** and **Git** on your PATH. Use a Git version that supports `git switch` and `git restore`. The [GitHub CLI](https://cli.github.com/) is optional.

### Install from source

With [pipx](https://pipx.pypa.io/), install the command in an isolated environment and run it from any repository.

```sh
git clone https://github.com/krj29b/gitcockpit.git
pipx install ./gitcockpit
gitcockpit ./gitcockpit
```

If you already have an active Python virtual environment, you can install from the cloned directory instead.

```sh
cd gitcockpit
python -m pip install -e .
python -m gitcockpit
```

### Open a repository

```sh
gitcockpit                              # Current directory
gitcockpit ~/projects/my-app            # Another working copy
gitcockpit . --limit 500                # Search a longer history
gitcockpit . --no-issues                # Start with Issues hidden
```

| Argument | Meaning | Default |
| --- | --- | --- |
| `repo` | Path to a Git working copy (root or subdirectory). | `.` |
| `--limit N` | Maximum number of commits to load | `100` |
| `--no-issues` | Hide the Issues tab at startup | Issues visible |
| `--watch-interval S` | Seconds between working-tree status polls (`0` to disable) | `5.0` |
| `-h`, `--help` | Print usage and exit | |

## A first commit

1. Open **Status** and highlight a changed file. Review its diff in the preview pane.
2. Press **Space** to stage the file. Repeat for each file you want in the commit.
3. Press **Shift+C**, enter a commit message, and submit it.
4. Open **Commits** and highlight the new commit to inspect its file statistics and patch.

If a commit fails or you cancel the dialog, GitCockpit keeps your message until you quit. Press **Shift+C** to continue with it.

**Space acts on the whole file.** If the file already has staged changes, Space unstages it and keeps your working copy intact. The Status preview compares the working copy with `HEAD`, so it can include both staged and unstaged edits. For a partially staged file, check `git diff --cached` before committing.

## Explore the repository

| Tab | What you can do |
| --- | --- |
| **Commits** | Find a commit by hash, author, or subject. Inspect its patch and change statistics, load more history (`L`), cherry-pick (`y`), revert (`v`), or reset (`R`). |
| **Status** | Review working tree changes, preview untracked text files, stage/unstage (`Space`, `a`, `u`), discard (`x`), open in `$EDITOR` (`e`), run pre-commit checks, and commit (`Shift+C`, with amend and optional AI drafting). |
| **Branches** | Filter by branch name, tip hash, or subject. Switch branches, create (`b`), delete (`d`), fetch (`f`), pull (`p`), push (`Shift+P`), merge (`M`), or rebase (`B`). |
| **Tags** | Browse tags with `git show` previews, create (`t`), delete (`d`), and push tags. |
| **Stashes** | Create (`s`), inspect diffs, pop, apply, and drop stashes. |
| **Files** | Browse the working directory (excluding `.git` and cache dirs), cycle Content / Blame / History (`m`), and open files in `$EDITOR` (`e`). |
| **Search** | Run repository-wide search (`rg` with `git grep` fallback), preview highlighted lines, and open matches in `$EDITOR` (`e`). |
| **Tasks** | Auto-detect and run project tasks from `Makefile`, `justfile`, `package.json`, and `pyproject.toml` with live streaming output and cancellation. |
| **PRs** | Inspect GitHub Pull Requests and CI check statuses via `gh`, and open PRs in the browser (`o`). Automatically hidden when `gh` is unavailable. |
| **Issues** | Keep local tasks alongside issues fetched from GitHub, create linked branches (`B`), scan `TODO`/`FIXME`/`HACK` comments to promote them to issues, and open GitHub issues in the browser (`o`). |
| **Notes** | Persistent per-repository Markdown scratchpad stored in `.git/repo_notes.md` (`Ctrl+S` to save, never appears in `git status`). |

Press **/** to filter commits, branches, and issues. Matching ignores case. Press **Esc** to clear the filter. Search covers the commits already loaded, so increase `--limit` or press **L** to load more.

## Keyboard shortcuts

The footer lists the shortcuts for the current tab. Other shortcuts appear on the toolbar buttons.

Uppercase shortcuts use **Shift**. In particular, **c** changes a local issue's state while **Shift+C** opens the commit dialog.

| Key | Action |
| --- | --- |
| `/` / `Esc` | Focus search / clear the filter. In a dialog, `Esc` cancels |
| `r` | Refresh repository data |
| `Space` / `a` / `u` / `x` | Stage/unstage file, stage all, unstage all, discard file (Status) |
| `Shift+C` | Open the commit dialog (supports amend and AI draft) |
| `L` / `y` / `v` / `R` | Load more commits, cherry-pick, revert, reset (Commits) |
| `b` / `d` / `f` / `M` / `B` | New branch, delete branch/tag, fetch, merge, rebase |
| `p` / `Shift+P` | Pull / push using the current Git configuration |
| `t` / `s` | Create tag / stash changes |
| `m` / `e` | Cycle file view mode (Files) / open in `$EDITOR` or edit local issue |
| `i` / `n` / `c` / `o` | Toggle Issues tab, new local issue, close/reopen local issue, open GitHub issue/PR in browser |
| `Ctrl+S` | Save repository notes (Notes tab) |
| `Shift+Y` | Copy active item (commit hash, branch, file path, PR/issue `#id`) to clipboard |
| `Ctrl+O` | Open multi-repo switcher (recent repositories or path) |
| `Ctrl+B` / `Ctrl+X` | Open dist artifact builder modal / cancel running build |
| `Ctrl+U` | Open release upload & PyPI publish handoff modal |
| `q` | Quit |

Pull runs `git pull` directly. Push runs `git push` directly; if a branch has no upstream yet, GitCockpit prompts you to choose a remote and confirm setting upstream tracking (`git push -u <remote> <branch>`) before retrying. The branch deletion dialog also offers force deletion, which can remove a branch with unmerged commits.

Merge and rebase confirmations apply to the displayed branch and commit. If HEAD moves, refresh and confirm again. When a merge, rebase, cherry-pick or revert fails, GitCockpit leaves conflict resolution to you. Inspect `git status` before deciding whether to continue or abort in Git.

Refreshing clears the checks badge because file contents can change while their Git status stays the same.

## Issue tracking

### Local tasks

Press **n** to capture a task with a title, description, and label. Use **c** to close it or reopen it later. These actions stay local.

GitCockpit resolves your repository's per-worktree Git metadata directory (`git rev-parse --git-dir`) and saves tasks in `local_issues.json` inside that directory (for example `.git/local_issues.json`, or `.git/worktrees/<name>/local_issues.json` in a linked worktree). A regular push won't share them, a fresh clone won't contain them, and **Stage All** cannot stage them.

If no Git working-tree metadata directory is available, local issue writes are disabled instead of writing into the working tree. If an older working-tree `local_issues.json` is present, GitCockpit prompts you to migrate it into the Git metadata directory.

### GitHub issues

For a repository hosted on GitHub, install the GitHub CLI and check that it's signed in.

```sh
gh auth status
```

Open **Issues** and select **Sync GitHub (gh)** to fetch up to 30 issues with `gh issue list`. GitCockpit displays them alongside local tasks for the current session. Fetching is read-only. Creating or closing a local task never updates GitHub.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| GitCockpit can't find a repository | Run `git status` in the target directory and launch GitCockpit from the working copy's root. |
| A recent external change is missing | Press `r` to refresh, then `Esc` to clear any active search. |
| Push or pull fails | Run `git branch -vv` to inspect upstream tracking and `git remote -v` to check the remote. |
| GitHub issues don't load | Run `gh issue list --limit 30` from the same directory to check authentication and repository access. |

## Development

From a checkout with [uv](https://docs.astral.sh/uv/) installed, run the app and project checks with the development dependencies.

```sh
uv sync --group dev
uv run gitcockpit .
uv run pytest --cov=gitcockpit
uv run ruff check .
uv run pyright
```

### Quality gate

Run `uv run python scripts/quality_gate.py` for all static checks and the full test suite with branch coverage across two pytest workers (`-n 2`). Each static command has a two-minute limit. Pytest prints test names and the 15 slowest phases. If a test stalls, pytest dumps thread stacks after 30 seconds. An independent watchdog stops the test process tree at 45 seconds per active test including setup and teardown. The pytest stage has a 15-minute limit.

Each run has its own directory under `build/quality/`. Look in `summary.txt` for step and module timings and `progress*.jsonl` for each worker's last test and phase. A completed pytest run also writes `junit.xml` and `.coverage`. On failure, CI retains the timing summary and progress files for seven days.

For a focused serial check, copy the test name from the log. This command runs only the pagination scenario.

```sh
uv run python -m pytest -vv --durations=10 -o faulthandler_timeout=30 tests/test_app.py::test_load_more_commits
```

For bug reports, [open a GitHub issue](https://github.com/krj29b/gitcockpit/issues) with your OS, terminal, Python and Git versions, and the steps to reproduce the problem. Remove private repository details from logs and screenshots.

## License

[MIT](LICENSE)
