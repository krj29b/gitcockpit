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
| `repo` | Path to a working copy. Use the repository root for predictable issue storage. | `.` |
| `--limit N` | Maximum number of commits to load | `100` |
| `--no-issues` | Hide the Issues tab at startup | Issues visible |
| `-h`, `--help` | Print usage and exit | |

## A first commit

1. Open **Status** and highlight a changed file. Review its diff in the preview pane.
2. Press **Space** to stage the file. Repeat for each file you want in the commit.
3. Press **Shift+C**, enter a commit message, and submit it.
4. Open **Commits** and highlight the new commit to inspect its file statistics and patch.

**Space acts on the whole file.** If the file already has staged changes, Space unstages it and keeps your working copy intact. The Status preview compares the working copy with `HEAD`, so it can include both staged and unstaged edits. For a partially staged file, check `git diff --cached` before committing.

## Explore the repository

| Tab | What you can do |
| --- | --- |
| **Commits** | Find a commit by hash, author, or subject. Inspect its patch and change statistics. |
| **Status** | Review working tree changes, preview untracked text files, and stage or unstage files. |
| **Branches** | Filter by branch name, tip hash, or subject. Switch branches, create one, or delete a local branch. |
| **Files** | Browse the working directory as a tree and select a file to read its contents. |
| **Issues** | Keep local tasks alongside issues fetched from GitHub. |

Press **/** to filter commits, branches, and issues. Matching ignores case. Press **Esc** to clear the filter. Search covers the commits already loaded, so increase `--limit` if an older commit is missing.

## Keyboard shortcuts

Uppercase shortcuts use **Shift**. In particular, **c** changes a local issue's state while **Shift+C** opens the commit dialog.

| Key | Action |
| --- | --- |
| `/` / `Esc` | Focus search / clear the filter |
| `r` | Refresh repository data |
| `Space` | Stage or unstage the highlighted file |
| `Shift+C` | Open the commit dialog |
| `b` | Create a branch and switch to it |
| `d` | Open the deletion dialog for the selected branch |
| `p` / `Shift+P` | Pull / push using the current Git configuration |
| `i` | Show or hide Issues |
| `n` | Create a local issue |
| `c` | Close or reopen the selected local issue |
| `q` | Quit |

Pull and push run `git pull` and `git push` directly. If a new branch has no upstream, configure one in Git before trying again. The branch deletion dialog also offers force deletion, which can remove a branch with unmerged commits.

## Issue tracking

### Local tasks

Press **n** to capture a task with a title, description, and label. Use **c** to close it or reopen it later. These actions stay local.

When you open a repository root with a `.git` directory, GitCockpit saves tasks in `.git/local_issues.json`. A regular push won't share them, and a fresh clone won't contain them.

> **Note:** If the directory you open has no `.git` directory of its own, GitCockpit writes `local_issues.json` directly into that directory. This can happen in a subdirectory or a linked worktree where `.git` is a file. Check **Status** before staging so you don't commit personal notes.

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

For bug reports, [open a GitHub issue](https://github.com/krj29b/gitcockpit/issues) with your OS, terminal, Python and Git versions, and the steps to reproduce the problem. Remove private repository details from logs and screenshots.

## License

[MIT](LICENSE)
